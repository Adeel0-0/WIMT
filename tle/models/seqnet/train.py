"""SeqNet: fit / predict / save / load, mirroring tle.models.lgbm_q.LgbmQuantile.

predict() returns PRED_SCHEMA (q10, q50, q90 of the residual r), one row per example row in
the SAME order. q50 is monotone in ETA along target_seq and quantiles never cross by
construction; q10/q90 are additionally made ETA-monotone with tle.models.order.monotone.
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

import numpy as np
import polars as pl
import torch

from tle.features.contract import PRED_SCHEMA
from tle.models.order import monotone
from tle.models.seqnet.data import HIST_FEATS, Packed, fit_stats, pack, sample_groups, scatter
from tle.models.seqnet.model import SeqNetModule, pinball_loss

VERSION = "seqnet/1"

DEFAULT_PARAMS: dict = {
    "d": 64, "n_heads": 4, "n_layers": 2, "dropout": 0.05,
    "lr": 2e-3, "weight_decay": 1e-4, "batch_groups": 1024, "epochs": 20, "patience": 3,
    "warmup_frac": 0.02, "clip": 1.0, "seed": 17, "threads": 8, "use_history": False,
    "max_minutes": None, "k_max": 16,
}


def _tensors(p: Packed, idx: np.ndarray) -> dict[str, torch.Tensor]:
    out = {"g_num": torch.from_numpy(p.g_num[idx]), "g_cat": torch.from_numpy(p.g_cat[idx]),
           "t_num": torch.from_numpy(p.t_num[idx]), "h": torch.from_numpy(p.h[idx]),
           "r": torch.from_numpy(p.r[idx]), "lab": torch.from_numpy(p.lab[idx])}
    out["hist"] = torch.from_numpy(p.hist[idx]) if p.hist is not None else None
    return out


class SeqNet:
    def __init__(self, **params):
        self.params = {**DEFAULT_PARAMS, **params}
        self.stats: dict = {}
        self.net: SeqNetModule | None = None
        self.history: list[dict] = []
        self.best_epoch = -1
        self.fit_seconds = 0.0
        self.train_groups = 0
        self.valid_groups = 0

    # ---------------------------------------------------------------- helpers
    def _build_net(self, p: Packed) -> SeqNetModule:
        pr = self.params
        return SeqNetModule(p.g_num.shape[1], p.t_num.shape[2], len(self.stats["category_vocab"]),
                            k_max=max(int(pr["k_max"]), p.k), d=int(pr["d"]),
                            n_heads=int(pr["n_heads"]), n_layers=int(pr["n_layers"]),
                            dropout=float(pr["dropout"]),
                            hist_feats=HIST_FEATS if pr["use_history"] else 0)

    def _pack(self, ex: pl.DataFrame, events: pl.DataFrame | None) -> Packed:
        if self.params["use_history"] and events is None:
            raise ValueError("use_history=True needs `events` (tle.models.seqnet.data.load_events)")
        return pack(ex, self.stats, events=events if self.params["use_history"] else None)

    @torch.no_grad()
    def _eval_loss(self, p: Packed, bs: int = 4096) -> float:
        self.net.eval()
        tot, n = 0.0, 0.0
        for s in range(0, p.n_groups, bs):
            b = _tensors(p, np.arange(s, min(s + bs, p.n_groups)))
            q = self.net(b["g_num"], b["g_cat"], b["t_num"], b["h"], b["hist"])
            m = float(b["lab"].sum())
            if m:
                tot += float(pinball_loss(q, b["r"], b["lab"])) * m
                n += m
        return tot / max(n, 1.0)

    # ---------------------------------------------------------------- fit
    def fit(self, train_ex: pl.DataFrame, valid_ex: pl.DataFrame | None = None, *,
            max_groups: int | None = None, epochs: int | None = None,
            events: pl.DataFrame | None = None, log=print) -> "SeqNet":
        t0 = time.perf_counter()
        pr = self.params
        if epochs is not None:
            pr["epochs"] = int(epochs)
        torch.set_num_threads(int(pr["threads"]))
        torch.manual_seed(int(pr["seed"]))
        rng = np.random.default_rng(int(pr["seed"]))

        train_ex = sample_groups(train_ex, max_groups, seed=int(pr["seed"]))
        self.stats = fit_stats(train_ex)
        tr = self._pack(train_ex, events)
        keep = np.flatnonzero(tr.lab.any(axis=1))           # groups with >= 1 label
        if keep.size == 0:
            raise ValueError("SeqNet.fit: no label_eligible rows with non-null r")
        va = self._pack(valid_ex, events) if valid_ex is not None and valid_ex.height else None
        self.train_groups, self.valid_groups = int(keep.size), (va.n_groups if va else 0)

        self.net = self._build_net(tr)
        opt = torch.optim.AdamW(self.net.parameters(), lr=float(pr["lr"]),
                                weight_decay=float(pr["weight_decay"]))
        bs = int(pr["batch_groups"])
        steps_per_epoch = max(1, math.ceil(keep.size / bs))
        total = steps_per_epoch * int(pr["epochs"])
        warm = max(1, int(total * float(pr["warmup_frac"])))

        def lr_lambda(step: int) -> float:
            if step < warm:
                return (step + 1) / warm
            return 0.5 * (1 + math.cos(math.pi * min(1.0, (step - warm) / max(1, total - warm))))

        sched = torch.optim.lr_scheduler.LambdaLR(opt, lr_lambda)
        best, best_state, bad = float("inf"), None, 0
        self.history = []
        deadline = t0 + 60 * float(pr["max_minutes"]) if pr["max_minutes"] else None
        for ep in range(int(pr["epochs"])):
            self.net.train()
            te = time.perf_counter()
            perm = rng.permutation(keep)
            run, nb = 0.0, 0
            for s in range(0, perm.size, bs):
                b = _tensors(tr, np.sort(perm[s:s + bs]))
                q = self.net(b["g_num"], b["g_cat"], b["t_num"], b["h"], b["hist"])
                loss = pinball_loss(q, b["r"], b["lab"])
                opt.zero_grad(set_to_none=True)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(self.net.parameters(), float(pr["clip"]))
                opt.step()
                sched.step()
                run += float(loss.detach())
                nb += 1
            tl = run / max(nb, 1)
            vl = self._eval_loss(va) if va is not None else tl
            rec = {"epoch": ep + 1, "train_pinball": round(tl, 4), "valid_pinball": round(vl, 4),
                   "lr": opt.param_groups[0]["lr"], "seconds": round(time.perf_counter() - te, 1)}
            self.history.append(rec)
            if log:
                log(f"[seqnet] epoch {ep + 1}/{pr['epochs']} train={tl:.4f} valid={vl:.4f} "
                    f"({rec['seconds']}s)")
            if vl < best - 1e-5:
                best, bad, self.best_epoch = vl, 0, ep + 1
                best_state = {k: v.detach().clone() for k, v in self.net.state_dict().items()}
            else:
                bad += 1
                if bad >= int(pr["patience"]):
                    break
            if deadline and time.perf_counter() > deadline:
                if log:
                    log("[seqnet] time budget reached")
                break
        if best_state is not None:
            self.net.load_state_dict(best_state)
        self.net.eval()
        self.fit_seconds = time.perf_counter() - t0
        return self

    # ---------------------------------------------------------------- predict
    @torch.no_grad()
    def predict_packed(self, p: Packed, bs: int = 4096) -> np.ndarray:
        """(G, K, 3) raw network quantiles of r."""
        if self.net is None:
            raise RuntimeError("SeqNet not fitted")
        torch.set_num_threads(int(self.params["threads"]))
        self.net.eval()
        out = np.empty((p.n_groups, p.k, 3), dtype=np.float32)
        for s in range(0, p.n_groups, bs):
            b = _tensors(p, np.arange(s, min(s + bs, p.n_groups)))
            out[s:s + bs] = self.net(b["g_num"], b["g_cat"], b["t_num"], b["h"], b["hist"]).numpy()
        return out

    def predict(self, ex: pl.DataFrame, *, events: pl.DataFrame | None = None,
                order: bool = True) -> pl.DataFrame:
        p = self._pack(ex, events)
        Q = scatter(p, self.predict_packed(p))
        hz = ex.get_column("horizon_min").cast(pl.Float64).fill_nan(None).is_null().to_numpy()
        Q[hz] = np.nan                                       # no anchor -> no forecast
        pred = pl.DataFrame({c: Q[:, j] for j, c in enumerate(PRED_SCHEMA)}, schema=PRED_SCHEMA,
                            nan_to_null=True)
        return monotone(ex, pred) if order else pred

    # ---------------------------------------------------------------- io
    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.mkdir(parents=True, exist_ok=True)
        torch.save(self.net.state_dict(), p / "model.pt")
        meta = {"version": VERSION, "torch": torch.__version__, "params": self.params,
                "net_cfg": self.net.cfg, "stats": self.stats, "history": self.history,
                "best_epoch": self.best_epoch, "train_groups": self.train_groups,
                "valid_groups": self.valid_groups, "fit_seconds": round(self.fit_seconds, 2)}
        (p / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: str | Path) -> "SeqNet":
        p = Path(path)
        meta = json.loads((p / "meta.json").read_text(encoding="utf-8"))
        m = cls(**meta["params"])
        m.stats = meta["stats"]
        m.history = meta.get("history", [])
        m.best_epoch = meta.get("best_epoch", -1)
        m.train_groups = meta.get("train_groups", 0)
        m.valid_groups = meta.get("valid_groups", 0)
        m.fit_seconds = meta.get("fit_seconds", 0.0)
        m.net = SeqNetModule(**meta["net_cfg"])
        m.net.load_state_dict(torch.load(p / "model.pt", map_location="cpu", weights_only=True))
        m.net.eval()
        return m


__all__ = ["SeqNet", "DEFAULT_PARAMS", "VERSION"]
