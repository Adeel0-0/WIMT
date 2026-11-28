"""SeqNet network (design §9.6; CPU or CUDA, AMP-safe head).

  forecast vector  -> MLP -> g (d)
  own history (opt)-> GRU -> added to g
  per-target tokens: MLP(t_num) + g + slot embedding -> causal Transformer encoder
                     (stop k attends to stops <= k; padding only trails, so never attended)
  head -> per target (z, s_lo, s_hi)

Monotone median ETA in minutes after issue_at (h_k = horizon_min = carry-forward ETA):
  eta_1 = h_1 + S*z_1
  eta_k = eta_{k-1} + softplus(h_k - h_{k-1} + S*z_k)          (k >= 2, strictly increasing)
  q50_k = eta_k - h_k   (a residual r, so ETA = sched_target_arr + d_last + q50)
  q10_k = q50_k - W*softplus(s_lo_k),  q90_k = q50_k + W*softplus(s_hi_k)   (non-crossing)
"""
from __future__ import annotations

import torch
from torch import nn
from torch.nn import functional as F

OUT_SCALE = 10.0      # S: head output scale in minutes
SPREAD_SCALE = 5.0    # W


class SeqNetModule(nn.Module):
    def __init__(self, n_g: int, n_t: int, n_cat: int, *, k_max: int = 16, d: int = 64,
                 n_heads: int = 4, n_layers: int = 2, dropout: float = 0.05,
                 hist_feats: int = 0):
        super().__init__()
        self.cfg = dict(n_g=n_g, n_t=n_t, n_cat=n_cat, k_max=k_max, d=d, n_heads=n_heads,
                        n_layers=n_layers, dropout=dropout, hist_feats=hist_feats)
        self.wd_emb = nn.Embedding(8, 4)
        self.cat_emb = nn.Embedding(n_cat + 1, 8)
        self.g_mlp = nn.Sequential(nn.Linear(n_g + 12, 2 * d), nn.GELU(), nn.Linear(2 * d, d))
        self.hist = nn.GRU(hist_feats, d, batch_first=True) if hist_feats else None
        self.t_mlp = nn.Sequential(nn.Linear(n_t, 2 * d), nn.GELU(), nn.Linear(2 * d, d))
        self.pos = nn.Embedding(k_max, d)
        layer = nn.TransformerEncoderLayer(d, n_heads, dim_feedforward=2 * d, dropout=dropout,
                                           activation="gelu", batch_first=True, norm_first=True)
        self.enc = nn.TransformerEncoder(layer, n_layers, enable_nested_tensor=False)
        self.norm = nn.LayerNorm(d)
        self.head = nn.Linear(d, 3)
        nn.init.zeros_(self.head.weight)
        nn.init.zeros_(self.head.bias)

    def forward(self, g_num, g_cat, t_num, h, hist=None):
        B, K, _ = t_num.shape
        g = torch.cat([g_num, self.wd_emb(g_cat[:, 0]), self.cat_emb(g_cat[:, 1])], dim=1)
        g = self.g_mlp(g)
        if self.hist is not None and hist is not None:
            _, hn = self.hist(hist)
            g = g + hn[-1]
        x = self.t_mlp(t_num) + g[:, None, :] + self.pos.weight[:K][None]
        causal = torch.triu(torch.full((K, K), float("-inf"), device=x.device), diagonal=1)
        x = self.norm(self.enc(x, mask=causal))
        # The monotone ETA head (cumsum of minutes) always runs in fp32, also under AMP:
        # bf16/fp16 cannot resolve a minute at horizons of several hundred minutes.
        z, s_lo, s_hi = self.head(x).float().unbind(-1)
        with torch.autocast(device_type=x.device.type, enabled=False):
            return quantiles_from_head(z, s_lo, s_hi, h.float())


def quantiles_from_head(z, s_lo, s_hi, h):
    """(B, K) head outputs + horizon h -> (B, K, 3) residual quantiles (q10, q50, q90)."""
    dh = h[:, 1:] - h[:, :-1]
    first = h[:, :1] + OUT_SCALE * z[:, :1]
    inc = F.softplus(dh + OUT_SCALE * z[:, 1:])
    eta = torch.cumsum(torch.cat([first, inc], dim=1), dim=1)
    q50 = eta - h
    q10 = q50 - SPREAD_SCALE * F.softplus(s_lo)
    q90 = q50 + SPREAD_SCALE * F.softplus(s_hi)
    return torch.stack([q10, q50, q90], dim=-1)


def pinball_loss(q: torch.Tensor, r: torch.Tensor, mask: torch.Tensor,
                 taus=(0.1, 0.5, 0.9)) -> torch.Tensor:
    """Mean pinball loss over masked (B, K) targets and the 3 quantiles. Masked-out targets
    (padding, ineligible, unknown r) contribute nothing, NaN r included."""
    tau = torch.tensor(taus, dtype=q.dtype, device=q.device)
    rr = torch.where(mask, r, torch.zeros_like(r))
    u = rr[..., None] - q
    loss = torch.maximum(tau * u, (tau - 1.0) * u).mean(-1)
    m = mask.to(q.dtype)
    return (loss * m).sum() / m.sum().clamp_min(1.0)


__all__ = ["SeqNetModule", "quantiles_from_head", "pinball_loss", "OUT_SCALE", "SPREAD_SCALE"]
