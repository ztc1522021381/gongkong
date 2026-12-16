/* ============================================================
   应用状态：全部模块共享的那一份 S。
   拆模块时每个模块都从这里读，不要各自再存一份。
   ============================================================ */
const S = {
  task: "q1", spec: null, code: "", codeSource: "",
  trace: [], summary: null, inj: {}, cycles: 0, fromAgent: false,
  cur: 0, playing: false, speed: 1, timer: null, playSeq: 0,
  agentBusy: false, agentEs: null, agentTraces: 0, busyReplay: false,
  projects: [],
  // 方向
  directions: [], direction: "plc", dirCfg: null,
  // 产物与运行（阶段 2）
  runId: null, artifacts: [], runs: [], panelOpen: false,
  // 会话：后端状态按 (session, task) 隔离，SESSION 定义在 core.js
  session: SESSION,
  // 模型
  model: "",
  acceptance: null,
  hist: [],
};

const curState = () => (S.cur > 0 && S.trace[S.cur - 1]) ? S.trace[S.cur - 1].state : {};
const curStepLabel = () => {
  if (!S.spec || S.cur === 0) return "—";
  const st = curState();
  return stepName(st[S.spec.state_var], isFaultState(st));
};   // 顶栏/页脚同一口径
