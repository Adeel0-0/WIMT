import type { Api } from "./client";
import { normaliseScoreboard } from "./client";
import {
  MOCK_CORRIDOR,
  MOCK_INFO,
  mockBoard,
  mockCorridorRuns,
  mockExplain,
  mockFindRun,
  mockHistory,
  mockHold,
  mockRunView,
} from "../mock/engine";
import { MockEventSource, mockCreateSession, mockPatchSession, mockPushCrowd, mockSessionAt } from "../mock/stream";
import { mockGeoRuns, mockGeoStations, mockGeoTrack } from "../mock/geo";
import {
  mockAlerts,
  mockAssess,
  mockCandidates,
  mockChat,
  mockCrowdReport,
  mockCrowdReports,
  mockHandoff,
  mockSubscribe,
  mockSubscriptions,
  mockUnsubscribe,
} from "../mock/rider";
import scoreboardJson from "../mock/scoreboard_v2.json";
import { LAG_STRESS_V2 } from "../mock/lagStress";
import { mockLiveFetch, mockMode, mockNotYetInLake } from "../mock/live";
import { resolveMode } from "../lib/live";

const later = <T>(f: () => T): Promise<T> =>
  new Promise((resolve, reject) => {
    setTimeout(() => {
      try {
        resolve(f());
      } catch (e) {
        reject(e);
      }
    }, 40);
  });

export const mockApi: Api = {
  mock: true,
  info: () => later(() => MOCK_INFO),
  corridor: (s) => later(() => MOCK_CORRIDOR.filter((c) => s.includes(c.station))),
  corridorRuns: (_s, at) => later(() => mockCorridorRuns(at)),
  findRun: (no, date) =>
    later(() => {
      if (mockNotYetInLake(no)) throw new Error("404 no such run");
      return mockFindRun(no, date);
    }),
  run: (id, at) => later(() => mockRunView(id, at)),
  history: (id, seq, at) => later(() => mockHistory(id, seq, at)),
  board: (code, at, w = 120) => later(() => mockBoard(code, at, w)),
  explain: (fc) => later(() => mockExplain(fc)),
  hold: (r) => later(() => mockHold(r.at, r.run_id, r.station, r.minutes)),
  scoreboard: () => later(() => normaliseScoreboard({ ...scoreboardJson, lag_stress: LAG_STRESS_V2 })),
  createSession: (start, speed, paused) => later(() => mockCreateSession(start, speed, paused)),
  patchSession: (id, p) => later(() => mockPatchSession(id, p)),
  stream: (id) => new MockEventSource(id),
  connectionCandidates: (runId, station, session) => later(() => mockCandidates(runId, station, mockSessionAt(session))),
  assessConnection: (req, session) => later(() => mockAssess(req, req.at ?? mockSessionAt(session))),
  subscribe: (req) => later(() => mockSubscribe(req, mockSessionAt(req.session))),
  subscriptions: (session) => later(() => mockSubscriptions(session)),
  unsubscribe: (subId) => later(() => mockUnsubscribe(subId)),
  alerts: (session) => later(() => mockAlerts(session)),
  chat: (req) => new Promise((res, rej) => setTimeout(() => {
    try {
      res(mockChat(req, req.at ?? mockSessionAt(req.session)));
    } catch (e) {
      rej(e);
    }
  }, 600)),
  crowdReport: (req, session) =>
    later(() => {
      const r = mockCrowdReport(req, req.at ?? mockSessionAt(session));
      if (r.status !== "rejected") mockPushCrowd(session, r);
      return r;
    }),
  crowdReports: (session, stations) => later(() => mockCrowdReports(stations, mockSessionAt(session))),
  handoff: (req, session) => later(() => mockHandoff(req, req.at ?? mockSessionAt(session))),
  geoStations: (s) => later(() => mockGeoStations(s)),
  geoTrack: (s) => later(() => mockGeoTrack(s)),
  geoRuns: (s, at) => later(() => mockGeoRuns(s, at)),
  // Phase 8: replay unless VITE_MOCK_MODE=live (or ?mock=live); see mock/liveMode.ts.
  mode: () => resolveMode(() => later(mockMode)),
  liveFetch: (no) => new Promise((res) => setTimeout(() => res(mockLiveFetch(no)), 700)),
};
