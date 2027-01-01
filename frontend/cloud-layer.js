/* ============================================================================
 * A股短线决策终端 · WorkBuddy 云服务层
 * 负责：登录门禁 / 云数据库4表读写 / 文件存储 / 大模型截屏OCR / 自选同步
 * 依赖：CDN 全局 WorkBuddyCloud（index.global.js）
 * 所有 client 初始化均来自 publicConfig，不含任何长期密钥
 * ========================================================================== */
(function () {
  "use strict";

  // 来自 workbuddy_cloud_service activate 的 publicConfig（仅公开字段）
  const PUBLIC_CONFIG = {
    endpoint: "https://a-share-terminal-77569.app.workbuddy.host",
    oauthRelayBaseUrl: "https://www.workbuddy.cn/v2/as/genie-baas/oauth",
    publishableKey: "wbpk_wUVUEEAZ7gQ6K17bLxGaEz_fJYclxLRzTrl85gF7HD23lkUnoWRdf46",
  };

  if (!window.WorkBuddyCloud || typeof window.WorkBuddyCloud.createWorkBuddyCloud !== "function") {
    document.body.innerHTML =
      '<div style="padding:40px;font:14px/1.7 sans-serif;color:#e5e7eb;background:#090c11;min-height:100vh">' +
      '<b style="color:#f23645">云服务 SDK 加载失败</b><br>请检查网络后刷新页面重试。</div>';
    return;
  }

  const cloud = window.WorkBuddyCloud.createWorkBuddyCloud({
    endpoint: PUBLIC_CONFIG.endpoint,
    oauthRelayBaseUrl: PUBLIC_CONFIG.oauthRelayBaseUrl,
    publishableKey: PUBLIC_CONFIG.publishableKey,
  });
  window.__CLOUD__ = cloud;

  const DEMO_SNAP = window.__DEMO_SNAPSHOT__ || {};
  // 多前缀判断（JS String.startsWith 只接受单个参数）
  const startsAny = (s, prefixes) => prefixes.some(p => String(s).startsWith(p));
  let currentUser = null;
  let pendingOtp = null; // { phone, verificationId, isExistingUser }
  let sendCooldown = 0;

  // ---------- 原设备 30 天免登录：本地设备信任 + 主动续期保活 ----------
  // SDK 默认已把 session 存 localStorage 并自动用 refresh_token 续期，
  // 这里额外记录「本机登录信任期」，并在页面可见/定时检测时提前续期，
  // 避免 accessToken 过期边界或短暂刷新失败导致误弹登录页。
  const TRUST_KEY = "workbuddy-cloud.device-trust." + PUBLIC_CONFIG.publishableKey;
  const TRUST_DAYS = 30;
  const TRUST_MS = TRUST_DAYS * 24 * 3600 * 1000;
  const KEEPALIVE_MS = 5 * 60 * 1000;          // 每 5 分钟检查一次
  const REFRESH_AHEAD_MS = 30 * 60 * 1000;     // 距到期 30 分钟内主动续期
  let keepAliveTimer = null;
  let signedOutByUser = false;

  function readTrust() {
    try {
      const raw = localStorage.getItem(TRUST_KEY);
      if (!raw) return null;
      const obj = JSON.parse(raw);
      if (!obj || !obj.userId || !obj.loginAt) return null;
      return obj;
    } catch (_) { return null; }
  }
  function writeTrust(user) {
    if (!user || !user.id) return;
    const prev = readTrust();
    const now = Date.now();
    // 同设备同一账号且仍在 30 天信任期内：沿用首次登录时间，不顺延；
    // 到期后或换账号才重新起算 30 天
    const loginAt = (prev && prev.userId === user.id && prev.loginAt &&
                     prev.expiresAt && now < prev.expiresAt) ? prev.loginAt : now;
    const obj = {
      userId: user.id,
      loginAt,
      expiresAt: loginAt + TRUST_MS,
      days: TRUST_DAYS,
      lastSeenAt: now,
    };
    try { localStorage.setItem(TRUST_KEY, JSON.stringify(obj)); } catch (_) {}
  }
  function trustValid() {
    const t = readTrust();
    return !!(t && t.expiresAt && Date.now() < t.expiresAt);
  }
  function clearTrust() {
    try { localStorage.removeItem(TRUST_KEY); } catch (_) {}
  }
  function sessionOf(res) {
    // SDK 的 getSession() 返回 { data: session, error }，session 直接含 user；
    // 兼容少数包装成 { data: { session } } 的返回
    const d = res && res.data;
    if (!d) return null;
    return d.user ? d : (d.session && d.session.user ? d.session : null);
  }
  async function getActiveSession() {
    try {
      const res = await cloud.auth.getSession();
      let s = sessionOf(res);
      // 信任期内若 ensure() 因刷新冷却暂未拿到会话，主动强制刷新一次
      if (!s && trustValid() && !signedOutByUser && typeof cloud.auth.refreshSession === "function") {
        const r2 = await cloud.auth.refreshSession();
        s = sessionOf(r2);
      }
      return s;
    } catch (_) { return null; }
  }
  async function keepAliveTick() {
    if (signedOutByUser) return;
    try {
      const res = await cloud.auth.getSession();
      const s = sessionOf(res);
      if (s && typeof s.expiresAt === "number" && (s.expiresAt - Date.now() < REFRESH_AHEAD_MS)) {
        if (typeof cloud.auth.refreshSession === "function") {
          await cloud.auth.refreshSession();
        }
      }
    } catch (_) {}
  }
  function onVisibleTick() {
    if (document.visibilityState === "visible") keepAliveTick();
  }
  function startKeepAlive() {
    stopKeepAlive();
    keepAliveTimer = setInterval(keepAliveTick, KEEPALIVE_MS);
    // 页面从后台切回前台时立即检查续期
    document.addEventListener("visibilitychange", onVisibleTick);
    window.addEventListener("focus", keepAliveTick);
  }
  function stopKeepAlive() {
    if (keepAliveTimer) { clearInterval(keepAliveTimer); keepAliveTimer = null; }
    document.removeEventListener("visibilitychange", onVisibleTick);
    window.removeEventListener("focus", keepAliveTick);
  }

  // ---------- DOM 工具 ----------
  function $(id) { return document.getElementById(id); }
  function showGate() {
    $("auth-gate").style.display = "flex";
    $("app-shell").style.display = "none";
  }
  function showApp() {
    $("auth-gate").style.display = "none";
    $("app-shell").style.display = "flex";
  }
  function gateError(msg) {
    const el = $("auth-error");
    el.textContent = msg || "";
    el.style.display = msg ? "block" : "none";
  }
  function gateInfo(msg) {
    const el = $("auth-info");
    el.textContent = msg || "";
    el.style.display = msg ? "block" : "none";
  }
  function fmtErr(e) {
    if (!e) return "操作失败，请重试";
    return e.message || String(e);
  }

  // ---------- 登录界面交互 ----------
  function bindAuthUI() {
    const phoneIn = $("auth-phone");
    const codeIn = $("auth-code");
    const sendBtn = $("auth-send");
    const submitBtn = $("auth-submit");
    const wxBtn = $("auth-wechat");
    const wbBtn = $("auth-workbuddy");

    phoneIn.addEventListener("input", () => { gateError(""); });
    codeIn.addEventListener("input", () => { gateError(""); });

    sendBtn.addEventListener("click", async () => {
      gateError(""); gateInfo("");
      const phone = phoneIn.value.trim();
      if (!/^1\d{10}$/.test(phone)) {
        gateError("请输入正确的 11 位手机号");
        return;
      }
      sendBtn.disabled = true;
      try {
        const sent = await cloud.auth.sendOtp({ phone });
        if (sent.error) { gateError(fmtErr(sent.error)); return; }
        pendingOtp = { phone, verificationId: sent.data.verificationId, isExistingUser: sent.data.isExistingUser };
        gateInfo("验证码已发送，请在 60 秒内输入并登录");
        sendCooldown = 60;
        const timer = setInterval(() => {
          sendCooldown -= 1;
          if (sendCooldown <= 0) {
            clearInterval(timer);
            sendBtn.disabled = false;
            sendBtn.textContent = "重新获取验证码";
          } else {
            sendBtn.textContent = sendCooldown + "s 后重发";
          }
        }, 1000);
        sendBtn.textContent = "60s 后重发";
        codeIn.focus();
      } catch (e) {
        gateError(fmtErr(e));
        sendBtn.disabled = false;
      }
    });

    submitBtn.addEventListener("click", async () => {
      gateError("");
      const phone = phoneIn.value.trim();
      const token = codeIn.value.trim();
      if (!/^1\d{10}$/.test(phone)) { gateError("请输入正确的 11 位手机号"); return; }
      if (!token) { gateError("请输入验证码"); return; }
      if (!pendingOtp || pendingOtp.phone !== phone) {
        gateError("请先获取该手机号的验证码");
        return;
      }
      submitBtn.disabled = true;
      try {
        const done = await cloud.auth.verifyOtp({
          phone: pendingOtp.phone,
          verificationId: pendingOtp.verificationId,
          isExistingUser: pendingOtp.isExistingUser,
          token,
        });
        if (done.error) { gateError(fmtErr(done.error)); return; }
        pendingOtp = null;
        await enterApp(done.data && done.data.user);
      } catch (e) {
        gateError(fmtErr(e));
      } finally {
        submitBtn.disabled = false;
      }
    });

    // OAuth 回调落在站点根路径（根 index.html 即应用本体，无跳转丢参问题），
    // 保留 sharecode 等业务参数、去掉上一次的回调参数与旧路径
    function oauthRedirectTo() {
      const back = new URL(location.href);
      back.pathname = "/";
      for (const key of ["code", "state", "provider"]) back.searchParams.delete(key);
      return back.toString();
    }

    // 微信扫码 / 快捷登录
    wxBtn.addEventListener("click", async () => {
      gateError("");
      try {
        const r = await cloud.auth.signInWithOAuth({ provider: "wechat", redirectTo: oauthRedirectTo() });
        if (r.error) { gateError(fmtErr(r.error)); return; }
        location.assign(r.data.url);
      } catch (e) { gateError(fmtErr(e)); }
    });

    // WorkBuddy 账号登录
    wbBtn.addEventListener("click", async () => {
      gateError("");
      try {
        const r = await cloud.auth.signInWithOAuth({ provider: "workbuddy", redirectTo: oauthRedirectTo() });
        if (r.error) { gateError(fmtErr(r.error)); return; }
        location.assign(r.data.url); // 同标签页，保留 sessionStorage 中的 PKCE verifier
      } catch (e) { gateError(fmtErr(e)); }
    });

    $("auth-logout").addEventListener("click", async () => {
      signedOutByUser = true;
      clearTrust();
      stopKeepAlive();
      try { await cloud.auth.signOut(); } catch (_) {}
      currentUser = null;
      showGate();
    });
  }

  // OAuth 回调分发（必须在路由守卫之前执行）
  async function restoreAuth() {
    const url = new URL(location.href);
    if (url.searchParams.has("code") || url.searchParams.has("error")) {
      const provider = url.searchParams.get("provider");
      if (provider !== "workbuddy" && provider !== "wechat") {
        showGate();
        gateError("授权回调缺少有效的登录方式，请重新登录。");
        return;
      }
      const handler = provider === "workbuddy"
        ? cloud.auth.handleWorkBuddyCallback
        : cloud.auth.handleWechatWebCallback;
      if (typeof handler !== "function") {
        showGate();
        gateError("暂时无法使用此方式登录，请换用手机号验证码登录。");
        return;
      }
      try {
        // SDK 的 handleWorkBuddyCallback / handleWechatWebCallback 返回 { data: session, error }
        const res = await handler.call(cloud.auth);
        if (res.error) {
          showGate();
          gateError(fmtErr(res.error));
          return;
        }
        const oauthSession = sessionOf(res);
        if (oauthSession && oauthSession.user) {
          signedOutByUser = false;
          for (const k of ["code", "state", "provider"]) url.searchParams.delete(k);
          history.replaceState(null, "", url.pathname + url.search + url.hash);
          await enterApp(oauthSession.user);
          return;
        }
      } catch (e) {
        showGate();
        gateError(fmtErr(e));
        return;
      }
    }
    // 常规访问：恢复已有会话（信任期内容错重试一次，避免偶发刷新失败误踢登录页）
    try {
      let s = await getActiveSession();
      if (!s && trustValid() && !signedOutByUser) {
        await new Promise(r => setTimeout(r, 600));
        s = await getActiveSession();
      }
      if (!s) {
        clearTrust();
        showGate();
        return;
      }
      await enterApp(s.user);
    } catch (_) {
      showGate();
    }
  }

  // ---------- 数据组装 ----------
  function parseJson(v, fallback) {
    if (v == null) return fallback;
    if (typeof v === "object") return v;
    try { return JSON.parse(v); } catch (_) { return fallback; }
  }
  function asArray(v) { return Array.isArray(v) ? v : []; }

  function defaultStock(row) {
    const concept = row.concept && row.concept !== "待同步概念" ? row.concept : (row.board || "主板");
    const conceptPath = String(concept).split(/[·›\s]+/).filter(Boolean).slice(0, 3);
    const price = Number(row.price) || 0;
    const pct = Number(row.pct) || 0;
    return {
      code: row.code,
      name: row.name && !String(row.name).startsWith("待同步_") ? row.name : row.code,
      board: row.board || "主板 10%",
      price, pct,
      turnover: "-",
      turnoverRate: (Number(row.turnover_rate) || 0) + "%",
      volRatio: Number(row.vol_ratio) || 1,
      floatCap: (Number(row.market_cap_yi) || 0) + "亿",
      conceptPath,
      conceptId: "c_pending",
      role: "待同步",
      relevance: 0,
      addedDate: row.added_date || "",
      addedPrice: row.added_price == null ? null : Number(row.added_price),
      addedReturnPct: row.added_return_pct == null ? null : Number(row.added_return_pct),
      alerts: [],
      pinyin: row.code,
      auctionStatus: "待行情同步",
      totalScore: 0,
      grade: "待评估",
      keyLevels: { ma5Bias: "-", high20: "-", support: "-", resistance: "-", limitUpDist: "-" },
      orderBook: { asks: [], bids: [] },
      flow5d: [],
      tradePlan: { catalyst: "概念待同步", entry: "待盘前任务生成", invalidation: "待盘前任务生成" },
      scores: [],
      dna: { luCountYear: 0, ldCountYear: 0, maxStreak: "-", sealRate: "-", friedRate: "-", firstBoardPremium: "-", monthlyLu: [] },
      kline: [],
      peers: [],
      bucket: "异动观察",
      riskNotes: [],
      gene: null,
      newsCatalyst: null,
    };
  }

  // 资讯催化映射（供自选股动态标注）
  function buildCatalystMap(clusters) {
    const map = {};
    for (const c of clusters) {
      const sent = String(c.sentiment || "中性");
      const neg = /警示|分歧|澄清|利空|减持|回落/.test(sent);
      const heat = Number(c.heat) || 60;
      for (const rs of (c.relatedStocks || [])) {
        const code = String(rs.code || "");
        if (!code || map[code]) continue;
        const rel = Number(rs.relevance) || 60;
        map[code] = {
          catalystScore: Math.round(Math.min(99, rel * 0.55 + heat * 0.45) * (neg ? 0.72 : 1) * 10) / 10,
          role: rs.role || "关联股", sentiment: sent, negative: neg,
          clusterTitle: c.title || "", clusterId: c.id || "",
        };
      }
    }
    return map;
  }

  // v5：自选股不参与选股，按代码动态标注「符合哪些短线选股逻辑」
  function annotateWatchlistRows(watchlistRows, poolStocks, clusters) {
    const catMap = buildCatalystMap(clusters);
    const preAnn = DEMO_SNAP.watchlist_annotations || {};
    return watchlistRows.map(row => {
      const code = row.code;
      const pool = poolStocks[code];
      const cat = catMap[code];
      const offline = preAnn[code] || {};
      const inPool = Boolean(pool);
      let poolTags = pool ? asArray(pool.poolTags) : (cat ? ["资讯催化"] : asArray(offline.poolTags));
      let poolSources = pool ? asArray(pool.poolSources) : (cat ? ["new_news"] : asArray(offline.poolSources));
      // 依据云库实时涨幅/量比补充特征（用户导入新自选也能即时标注）
      const pct = Number(row.pct) || 0;
      const vr = Number(row.vol_ratio) || 1;
      const tr = Number(row.turnover_rate) || 0;
      const extra = [];
      if (pct >= 9.5) extra.push("涨停");
      else if (pct >= 7) extra.push("大涨前排");
      if (pct >= 7 && vr >= 1.5) extra.push("放量突破");
      if (tr >= 20) extra.push("高换手");
      if (cat) extra.push("资讯催化");
      poolTags = [...new Set([...poolTags, ...extra])].slice(0, 8);
      if (extra.length && !poolSources.length) poolSources = ["strong"];
      const parts = [];
      if (poolSources.includes("new_news") || cat) parts.push("资讯催化");
      if (poolSources.includes("strong")) parts.push("近期强势");
      if (poolSources.includes("hotspot")) parts.push("市场热点");
      const label = inPool ? (parts.join("·") || "短线池") : (parts.length ? parts.join("·") : "未入池");
      return {
        code, name: row.name && !String(row.name).startsWith("待同步_") ? row.name : code,
        board: row.board || "主板 10%",
        price: Number(row.price) || 0, pct,
        turnoverRate: tr ? tr + "%" : "0%",
        volRatio: vr,
        floatCap: Number(row.market_cap_yi) ? Number(row.market_cap_yi) + "亿" : "—",
        conceptPath: String(row.concept && row.concept !== "待同步概念" ? row.concept : (row.board || "主板")).split(/[·›\s]+/).filter(Boolean).slice(0, 3),
        addedReturnPct: row.added_return_pct == null ? null : Number(row.added_return_pct),
        totalScore: pool ? (Number(pool.totalScore) || 0) : 0,
        bucket: pool ? (pool.bucket || "") : "",
        riskNotes: pool ? asArray(pool.riskNotes) : [],
        inPool, poolSources, poolTags, label,
        factorScore: pool ? (Number(pool.factorScore) || 0) : (Number(offline.factorScore) || 0),
        newsCatalyst: cat || null,
        hitCount: new Set(poolSources).size + (cat ? 1 : 0),
      };
    });
  }

  const WATCHLIST_LIMIT = 100; // 自选观察/标注池限定：同花顺默认顺序前 100 只（不排序；与本地/15:10 同步/08:35 任务一致）

  function buildSnapshot(watchlistRows, snapRows, clusterRows, pickRows) {
    watchlistRows = (watchlistRows || []).slice(0, WATCHLIST_LIMIT);
    const latest = snapRows[0] || {};
    const clusters = clusterRows.length ? clusterRows.map(c => ({
      id: c.cluster_id || "",
      conceptId: c.concept_id || "",
      conceptPath: asArray(parseJson(c.concept_path, [])),
      title: c.title || "",
      heat: Number(c.heat) || 0,
      sentiment: c.sentiment || "中性",
      updateTime: c.update_time || "",
      sources: asArray(parseJson(c.sources_json, [])),
      relatedStocks: asArray(parseJson(c.related_stocks_json, [])),
      aiComment: asArray(parseJson(c.ai_comment_json, [])),
      articles: asArray(parseJson(c.articles_json, [])),
      linkageNote: c.linkage_note || "",
    })) : (DEMO_SNAP.hotspot_clusters || []);

    // v5 底座：选股域 = 每日全市场短线池（云库 pool_json 优先，否则内联融合快照的 120 只）
    const cloudPool = parseJson(latest.pool_json, null);
    const stocks = (cloudPool && Object.keys(cloudPool).length) ? cloudPool : (DEMO_SNAP.stocks || {});
    const poolMeta = parseJson(latest.pool_meta_json, null) || DEMO_SNAP.pool_meta || {};
    const poolCodes = Object.keys(stocks).sort((a, b) =>
      (Number(stocks[b].totalScore) || 0) - (Number(stocks[a].totalScore) || 0));
    const watchlistStocks = annotateWatchlistRows(watchlistRows, stocks, clusters);

    const snap = {
      generated_at: latest.generated_at ? new Date(latest.generated_at).toLocaleString("zh-CN") : (DEMO_SNAP.generated_at || "实时云库"),
      mode: "cloud",
      base_type: "daily_short_term_pool",
      pool_meta: poolMeta,
      pool_codes: poolCodes,
      market_overview: Object.assign({}, DEMO_SNAP.market_overview || {}, parseJson(latest.market_overview_json, {}) || {}),
      concepts: latest.concepts_json ? asArray(parseJson(latest.concepts_json, [])) : (DEMO_SNAP.concepts || []),
      northbound: Object.assign({}, DEMO_SNAP.northbound || {}, parseJson(latest.northbound_json, {}) || {}),
      briefing_picks: latest.briefing_picks_json ? asArray(parseJson(latest.briefing_picks_json, [])) : (DEMO_SNAP.briefing_picks || []),
      short_term_alerts: latest.short_term_alerts_json ? asArray(parseJson(latest.short_term_alerts_json, [])) : (DEMO_SNAP.short_term_alerts || []),
      ai_morning_summary: latest.ai_morning_summary || DEMO_SNAP.ai_morning_summary || "",
      stocks,
      watchlist_codes: watchlistRows.map(r => r.code),
      watchlist_stocks: watchlistStocks,
      watchlist_annotations: Object.fromEntries(watchlistStocks.map(x => [x.code, x])),
      hotspot_clusters: clusters,
      premarket_picks: pickRows.length ? pickRows.map(p => {
        const extra = parseJson(p.extra_json, {});
        const rich = (DEMO_SNAP.premarket_picks || []).find(x => x.code === p.code) || {};
        return {
          code: p.code,
          priority: p.priority,
          tag: extra.tag || rich.tag || "",
          totalScore: Number(p.total_score) || 0,
          compositeScore: extra.compositeScore || rich.compositeScore,
          fromNewsCatalyst: extra.fromNewsCatalyst != null ? extra.fromNewsCatalyst : (rich.fromNewsCatalyst || false),
          bucket: extra.bucket || rich.bucket || "",
          scores: asArray(parseJson(p.scores_json, [])),
          riskNotes: asArray(extra.riskNotes || rich.riskNotes || []),
          reasonTrend: p.reason_trend || rich.reasonTrend || "",
          reasonNews: p.reason_news || rich.reasonNews || "",
          expectOpen: p.expect_open || rich.expectOpen || "",
        };
      }) : (DEMO_SNAP.premarket_picks || []),
    };
    return snap;
  }

  // ---------- 进入应用 ----------
  async function enterApp(user) {
    currentUser = user || null;
    signedOutByUser = false;
    if (user && user.id) {
      writeTrust(user);
      startKeepAlive();
    }
    const name = (user && (user.name || user.phone || user.email)) || "已登录用户";
    const uEl = $("auth-user");
    if (uEl) uEl.textContent = name;
    gateError(""); gateInfo("");
    try {
      const [wl, snaps, clusters, picks] = await Promise.all([
        cloud.database.from("watchlist").select("*").order("code", { ascending: true }),
        cloud.database.from("daily_snapshots").select("*").order("trade_date", { ascending: false }).limit(1),
        cloud.database.from("hotspot_clusters").select("*").order("trade_date", { ascending: false }).limit(60),
        cloud.database.from("premarket_picks").select("*").order("trade_date", { ascending: false }).limit(60),
      ]);
      if (wl.error) throw wl.error;
      const snap = buildSnapshot(wl.data || [], snaps.data || [], clusters.data || [], picks.data || []);
      window.DASHBOARD_SNAPSHOT = snap;
      try {
        if (typeof window.startDashboard === "function") {
          window.startDashboard();
        }
      } catch (renderErr) {
        // 渲染异常不应把已登录用户踢回登录页：降级为离线融合快照渲染
        console.error("[enterApp] 渲染云端快照失败，降级离线快照：", renderErr);
        window.DASHBOARD_SNAPSHOT = DEMO_SNAP;
        if (typeof window.startDashboard === "function") window.startDashboard();
      }
      showApp();
      wireCloudActions(snap);
    } catch (e) {
      showGate();
      gateError("读取云端数据失败：" + fmtErr(e));
    }
  }

  // ---------- 云端自选操作与导入弹窗 ----------
  let liveSnap = null;
  function wireCloudActions(snap) { liveSnap = snap; }

  window.cloudOpenImport = async function () {
    const wrap = $("import-modal-wrap");
    const box = $("import-modal");
    wrap.classList.remove("hidden");
    box.innerHTML =
      '<div class="between" style="padding:10px 14px;border-bottom:1px solid var(--border);background:#0c1018;">' +
      '<b class="text-white" style="font-size:13px;">同花顺自选股导入（选择文件夹自动识别 / 截屏 / 文件）</b>' +
      '<button data-act="close-import" class="pill-btn">✕</button></div>' +
      '<div style="padding:14px;display:flex;flex-direction:column;gap:10px;">' +
      '<div class="card" style="border-color:rgba(96,165,250,0.45);">' +
      '<div class="text-blue bold" style="margin-bottom:5px;">1. 推荐：选择同花顺文件夹，自动识别自选股配置并上传</div>' +
      '<div style="color:#9ca3af;margin-bottom:8px;">选择同花顺安装目录或用户目录（如 <span class="mono">…\\同花顺\\mx_xxxxxx</span>），自动扫描识别 <span class="mono">SelfStockInfo.json / StockBlock.ini / *.sel / ZXG.blk</span>，解析代码后联网补齐真实名称与行情，覆盖云端自选股。</div>' +
      '<label class="pill-btn" style="background:#2563eb;color:#fff;cursor:pointer;display:inline-block;">选择同花顺文件夹<input id="ths-folder" type="file" webkitdirectory directory multiple class="hidden" /></label>' +
      '<div id="ths-status" class="text-muted" style="margin-top:8px;font-size:11px;"></div>' +
      '<div id="ths-picker" class="hidden" style="margin-top:8px;">' +
      '<div class="flex-row" style="gap:6px;align-items:center;flex-wrap:wrap;">' +
      '<span class="text-muted" style="font-size:11px;">识别到配置文件：</span>' +
      '<select id="ths-candidate" class="search-input" style="flex:1;min-width:180px;padding:4px 6px;"></select>' +
      '<button id="ths-upload" class="pill-btn" style="background:#089981;color:#fff;">解析并覆盖云端自选</button></div>' +
      '<div id="ths-preview" style="margin-top:6px;font-size:11px;"></div></div></div>' +
      '<div class="card"><div class="text-amber bold" style="margin-bottom:5px;">2. 备用：截屏智能识别（大模型 OCR）</div>' +
      '<div style="color:#9ca3af;margin-bottom:6px;">粘贴同花顺自选股截屏，或点下方上传图片；识别 6 位代码/名称/现价/涨幅后覆盖云端 watchlist 表。</div>' +
      '<textarea id="ocr-paste" class="search-input" style="width:100%;height:56px;padding:6px;" placeholder="也可直接粘贴自选股文本（每行含6位代码），免OCR"></textarea>' +
      '<div style="display:flex;gap:8px;margin-top:8px;flex-wrap:wrap;">' +
      '<label class="tag-blue" style="padding:5px 10px;cursor:pointer;display:inline-block;">上传同花顺截屏<input id="ocr-file" type="file" accept="image/*" class="hidden" /></label>' +
      '<button id="ocr-run" class="pill-btn" style="background:#2563eb;color:#fff;">识别并覆盖云端自选</button></div>' +
      '<div id="ocr-status" class="text-muted" style="margin-top:6px;font-size:11px;"></div></div>' +
      '<div class="card"><div class="text-blue bold" style="margin-bottom:5px;">3. 备用：单个配置文件解析导入</div>' +
      '<label class="tag-blue" style="padding:5px 10px;cursor:pointer;display:inline-block;">选择 SelfStockInfo.json / StockBlock.ini / .sel / ZXG.blk<input id="wl-file" type="file" accept=".json,.ini,.sel,.blk,.ebk,.txt,.csv" class="hidden" /></label>' +
      '<div id="wl-status" class="text-muted" style="margin-top:6px;font-size:11px;"></div></div>' +
      '</div>';

    const status = $("ocr-status");
    const ocrFile = $("ocr-file");
    let imageDataUrl = null;

    ocrFile.addEventListener("change", ev => {
      const f = ev.target.files && ev.target.files[0];
      if (!f) return;
      if (!/^image\//.test(f.type) || f.size > 8 * 1024 * 1024) {
        status.textContent = "仅支持 8MB 以内的图片文件";
        return;
      }
      const rd = new FileReader();
      rd.onload = () => {
        imageDataUrl = String(rd.result || "");
        status.textContent = "已载入图片 " + f.name + "，点击「识别并覆盖」开始解析。";
      };
      rd.readAsDataURL(f);
    });

    // 粘贴图片支持
    const pasteArea = $("ocr-paste");
    pasteArea.addEventListener("paste", ev => {
      const items = ev.clipboardData && ev.clipboardData.items;
      if (!items) return;
      for (const it of items) {
        if (it.type && it.type.indexOf("image/") === 0) {
          const f = it.getAsFile();
          const rd = new FileReader();
          rd.onload = () => {
            imageDataUrl = String(rd.result || "");
            status.textContent = "已识别剪贴板截屏，点击「识别并覆盖」开始解析。";
          };
          rd.readAsDataURL(f);
          ev.preventDefault();
          return;
        }
      }
    });

    $("ocr-run").addEventListener("click", async () => {
      const session = await getActiveSession();
      if (!session || !session.user) { gateError("请先登录"); showGate(); return; }
      const btn = $("ocr-run");
      btn.disabled = true;
      status.textContent = "正在识别…";
      try {
        let rows = [];
        const pasted = pasteArea.value.trim();
        if (imageDataUrl) {
          // 留档到文件存储（用户私有目录）
          try {
            const fname = `screenshots/${Date.now()}.png`;
            const p = cloud.storage.userPath(session.user.id, fname);
            const blob = await (await fetch(imageDataUrl)).blob();
            await cloud.storage.upload(p, blob, { contentType: blob.type || "image/png" });
          } catch (_) { /* 留档失败不阻断主流程 */ }

          const models = await cloud.llm.models.list();
          const vision = (models || []).find(m => m.supportsImages === true && m.disabled !== true);
          if (!vision) throw new Error("当前无可用视觉模型，请改用文本粘贴或文件导入");
          const sys = "你是A股自选股截屏识别助手。仅输出JSON数组，每个元素含 code(6位数字字符串)、name(股票简称)、price(数字,未知填0)、pct(数字百分比,未知填0)、turnover_rate(数字,未知填0)、vol_ratio(数字,未知填1)。不要输出任何解释文字。";
          const userMsg = [
            { type: "text", text: "请识别这张同花顺自选股截屏中的所有A股，按表格逐行输出。" },
            { type: "image_url", image_url: { url: imageDataUrl } },
          ];
          let answer = "";
          for await (const chunk of cloud.llm.chat.completions.create({
            model: vision.id,
            messages: [{ role: "system", content: sys }, { role: "user", content: userMsg }],
            stream: true,
          })) {
            const d = chunk.choices && chunk.choices[0] && chunk.choices[0].delta;
            if (d && d.content) answer += d.content;
          }
          const m = answer.match(/\[[\s\S]*\]/);
          if (!m) throw new Error("未能从识别结果中解析出股票列表");
          rows = JSON.parse(m[0]).filter(r => /^\d{6}$/.test(String(r.code)));
        } else if (pasted) {
          const codes = [...new Set((pasted.match(/(?<!\d)(00\d{4}|30\d{4}|60\d{4}|688\d{3}|8[2378]\d{4}|920\d{3})(?!\d)/g) || []))];
          rows = codes.map(c => ({ code: c, name: c, price: 0, pct: 0, turnover_rate: 0, vol_ratio: 1 }));
        } else {
          throw new Error("请上传截屏、粘贴图片，或在文本框粘贴自选股内容");
        }
        if (!rows.length) throw new Error("未识别到有效 A 股代码");
        const written = await replaceWatchlist(rows, "ocr_screenshot");
        status.textContent = `已覆盖云端自选股表：共 ${written} 只（识别 ${rows.length} 只）。`;
        await enterApp(currentUser);
      } catch (e) {
        status.textContent = "导入失败：" + fmtErr(e);
      } finally {
        btn.disabled = false;
      }
    });

    // ---- 1. 同花顺文件夹：自动识别自选股配置文件 ----
    const thsFolder = $("ths-folder");
    const thsStatus = $("ths-status");
    const thsPicker = $("ths-picker");
    const thsCandidate = $("ths-candidate");
    const thsPreview = $("ths-preview");
    const thsUpload = $("ths-upload");
    const THS_PRIORITY = { "selfstockinfo.json": 0, "stockblock.ini": 1, "zxg.blk": 3 };
    const THS_EXCLUDE = new Set(["000001", "000300", "000905", "399001", "399006"]);
    const A_SHARE_G = /(?<!\d)(00\d{4}|30\d{4}|60\d{4}|688\d{3}|8[2378]\d{4}|920\d{3})(?!\d)/g;
    let thsFiles = [];

    function isThsConfig(name) {
      const low = String(name || "").toLowerCase();
      const base = low.split("/").pop();
      return Object.prototype.hasOwnProperty.call(THS_PRIORITY, base) || base.endsWith(".sel") || base.endsWith(".ebk");
    }
    function thsPriority(name) {
      const base = String(name || "").toLowerCase().split("/").pop();
      return THS_PRIORITY[base] != null ? THS_PRIORITY[base] : 2;
    }
    async function decodeThs(file) {
      const buf = await file.arrayBuffer();
      const low = String(file.name || "").toLowerCase();
      try { return new TextDecoder(low.endsWith(".json") ? "utf-8" : "gbk").decode(buf); }
      catch (_) { return new TextDecoder("utf-8").decode(buf); }
    }
    function parseThsCodes(text, name) {
      const low = String(name || "").toLowerCase();
      let codes = [];
      if (low.endsWith(".json")) {
        try {
          const obj = JSON.parse(text);
          // SelfStockInfo.json 结构：[{C:"603106",...}]，优先取 C 字段
          if (Array.isArray(obj)) {
            for (const it of obj) {
              const c = it && (it.C || it.code);
              if (c && /^\d{6}$/.test(String(c))) codes.push(String(c));
            }
          }
          if (!codes.length) codes = (JSON.stringify(obj).match(A_SHARE_G) || []);
        } catch (_) { codes = (text.match(A_SHARE_G) || []); }
      } else if (low.endsWith("stockblock.ini")) {
        const lines = text.split(/\r?\n/);
        let inSelf = false; const sec = [];
        for (const ln of lines) {
          const s = ln.trim();
          if (s.startsWith("[") && s.endsWith("]")) { inSelf = /self|zxg|自选/i.test(s); continue; }
          if (inSelf) sec.push(s);
        }
        codes = ((sec.length ? sec.join("\n") : text).match(A_SHARE_G) || []);
      } else {
        for (const ln of text.split(/\r?\n/)) {
          const s = ln.trim();
          const m7 = /^[01](00\d{4}|30\d{4}|60\d{4}|688\d{3})$/.exec(s);
          if (m7) codes.push(m7[1]);
          else codes = codes.concat(s.match(A_SHARE_G) || []);
        }
      }
      return [...new Set(codes.map(c => String(c).padStart(6, "0")).filter(c => !THS_EXCLUDE.has(c)))];
    }
    // 浏览器端直连腾讯行情补齐真实名称/现价/涨幅（CORS: *），分批防 URL 过长
    async function enrichByQuote(codes) {
      const map = {};
      const BATCH = 60;
      for (let i = 0; i < codes.length; i += BATCH) {
        const chunk = codes.slice(i, i + BATCH);
        const q = chunk.map(c => (c.startsWith("6") || c.startsWith("9") ? "sh" : (startsAny(c, ["4", "8", "92"]) ? "bj" : "sz")) + c).join(",");
        try {
          const resp = await fetch("https://qt.gtimg.cn/q=" + q, { cache: "no-store" });
          const txt = new TextDecoder("gbk").decode(await resp.arrayBuffer());
          for (const line of txt.split(";")) {
            const m = /v_(?:sh|sz|bj)(\d{6})="([^"]+)"/.exec(line);
            if (!m) continue;
            const p = m[2].split("~");
            if (p.length > 32 && p[1] && p[1].trim()) {
              map[m[1]] = { name: p[1].trim(), price: parseFloat(p[3]) || 0, pct: parseFloat(p[32]) || 0, turnover_rate: parseFloat(p[38]) || 0, vol_ratio: parseFloat(p[49]) || 1 };
            }
          }
        } catch (_) { /* 单批失败不阻断整体 */ }
      }
      return map;
    }
    function buildThsRows(codes, quoteMap, existingMap) {
      return codes.map(c => {
        const q = quoteMap[c] || {};
        const old = (existingMap && existingMap[c]) || {};
        const name = q.name || (old.name && !/^待同步/.test(old.name) && old.name !== c ? old.name : c);
        return {
          code: c, name,
          board: startsAny(c, ["300", "301"]) ? "创业板 20%" : (c.startsWith("688") ? "科创板 20%" : (startsAny(c, ["8", "92", "43"]) ? "北交所 30%" : "主板 10%")),
          concept: (old.concept && old.concept !== "待同步概念") ? old.concept : "待同步概念",
          price: q.price || 0, pct: q.pct || 0,
          turnover_rate: q.turnover_rate || 0, vol_ratio: q.vol_ratio || 1,
          market_cap_yi: Number(old.market_cap_yi) || 0,
          added_date: old.added_date || null, added_price: old.added_price != null ? old.added_price : null,
          added_return_pct: old.added_return_pct != null ? old.added_return_pct : null,
        };
      });
    }
    function existingByCode() {
      const snap = liveSnap || window.DASHBOARD_SNAPSHOT || {};
      const out = {};
      const st = snap.stocks || {};
      if (Array.isArray(st)) for (const s of st) out[s.code] = s;
      else for (const k of Object.keys(st)) out[k] = st[k];
      return out;
    }
    async function showThsPreview(file) {
      thsPreview.textContent = "正在解析 " + file.name + " …";
      try {
        const txt = await decodeThs(file);
        const codes = parseThsCodes(txt, file.name);
        if (!codes.length) { thsPreview.textContent = "该文件未解析出有效 A 股代码，可换一个配置文件。"; thsUpload.disabled = true; return; }
        thsUpload.disabled = false;
        thsPreview.textContent = `已识别 ${codes.length} 只自选股（前 10：${codes.slice(0, 10).join("、")}${codes.length > 10 ? " …" : ""}）。点击「解析并覆盖云端自选」将联网补齐真实名称与行情后上传。`;
      } catch (e) { thsPreview.textContent = "解析失败：" + fmtErr(e); thsUpload.disabled = true; }
    }
    thsFolder.addEventListener("change", ev => {
      const files = Array.from(ev.target.files || []);
      thsFiles = files.filter(f => isThsConfig(f.name)).sort((a, b) => thsPriority(a.name) - thsPriority(b.name));
      thsPicker.classList.add("hidden");
      if (!thsFiles.length) {
        thsStatus.textContent = "在该文件夹下未找到自选股配置文件（SelfStockInfo.json / StockBlock.ini / *.sel / ZXG.blk），请确认选择的是同花顺用户目录或其上级目录。";
        return;
      }
      thsStatus.textContent = `已扫描文件夹，自动识别到 ${thsFiles.length} 个自选股配置文件，默认选中优先级最高的 ${thsFiles[0].name}。`;
      thsCandidate.innerHTML = thsFiles.map((f, i) => `<option value="${i}">${(f.webkitRelativePath || f.name)}</option>`).join("");
      thsPicker.classList.remove("hidden");
      showThsPreview(thsFiles[0]);
    });
    thsCandidate.addEventListener("change", () => {
      const f = thsFiles[Number(thsCandidate.value) || 0];
      if (f) showThsPreview(f);
    });
    thsUpload.addEventListener("click", async () => {
      const f = thsFiles[Number(thsCandidate.value) || 0];
      if (!f) return;
      const session = await getActiveSession();
      if (!session || !session.user) { gateError("请先登录"); showGate(); return; }
      thsUpload.disabled = true;
      thsStatus.textContent = "正在解析 " + f.name + " 并补齐真实名称/行情…";
      try {
        const txt = await decodeThs(f);
        const codes = parseThsCodes(txt, f.name);
        if (!codes.length) throw new Error("未解析出有效 A 股代码");
        const quoteMap = await enrichByQuote(codes);
        const rows = buildThsRows(codes, quoteMap, existingByCode());
        const named = rows.filter(r => r.name !== r.code).length;
        thsStatus.textContent = `已补齐真实名称 ${named}/${rows.length} 只，正在写入云端自选股…`;
        const written = await replaceWatchlist(rows, "ths_folder:" + f.name);
        thsStatus.textContent = `导入完成：已覆盖云端自选股表共 ${written} 只（来源 ${f.name}，真实名称 ${named} 只）。`;
        await enterApp(currentUser);
      } catch (e) {
        thsStatus.textContent = "导入失败：" + fmtErr(e);
      } finally { thsUpload.disabled = false; }
    });

    // ---- 3. 单个配置文件解析导入（同样补齐名称） ----
    const wlFile = $("wl-file");
    const wlStatus = $("wl-status");
    wlFile.addEventListener("change", async ev => {
      const f = ev.target.files && ev.target.files[0];
      if (!f) return;
      wlStatus.textContent = "正在解析 " + f.name + " …";
      try {
        const txt = await decodeThs(f);
        const codes = parseThsCodes(txt, f.name);
        if (!codes.length) throw new Error("未解析出有效 A 股代码");
        const quoteMap = await enrichByQuote(codes);
        const rows = buildThsRows(codes, quoteMap, existingByCode());
        const named = rows.filter(r => r.name !== r.code).length;
        const written = await replaceWatchlist(rows, "manual:" + f.name);
        wlStatus.textContent = `已覆盖云端自选股表：共 ${written} 只（真实名称 ${named} 只）。`;
        await enterApp(currentUser);
      } catch (e) {
        wlStatus.textContent = "解析失败：" + fmtErr(e);
      }
    });
  };

  async function replaceWatchlist(rows, source) {
    const session = await getActiveSession();
    if (!session || !session.user) throw new Error("请先登录");
    const unique = [];
    const seen = new Set();
    for (const r of rows) {
      const code = String(r.code).padStart(6, "0");
      if (seen.has(code)) continue;
      seen.add(code);
      unique.push({
        code,
        name: String(r.name || code).slice(0, 40),
        board: r.board || (startsAny(code, ["300", "301"]) ? "创业板 20%" : (code.startsWith("688") ? "科创板 20%" : (startsAny(code, ["8", "92"]) ? "北交所 30%" : "主板 10%"))),
        concept: (r.concept && r.concept !== "待同步概念") ? r.concept : "待同步概念",
        price: Number(r.price) || 0,
        pct: Number(r.pct) || 0,
        turnover_rate: Number(r.turnover_rate) || 0,
        vol_ratio: Number(r.vol_ratio) || 1,
        market_cap_yi: Number(r.market_cap_yi) || 0,
        added_date: r.added_date || null,
        added_price: r.added_price != null ? r.added_price : null,
        added_return_pct: r.added_return_pct != null ? r.added_return_pct : null,
        sync_source: source || "manual",
        updated_at: new Date().toISOString(),
      });
    }
    // 自选观察/标注池限定：仅保留同花顺默认顺序前 100 只写入云库（源头即收敛，四处一致）
    if (unique.length > WATCHLIST_LIMIT) unique.length = WATCHLIST_LIMIT;
    // 删除不在新清单中的旧行
    const kept = unique.map(r => r.code);
    const old = await cloud.database.from("watchlist").select("code");
    if (old.error) throw old.error;
    const removeCodes = (old.data || []).map(r => r.code).filter(c => !kept.includes(c));
    if (removeCodes.length) {
      const del = await cloud.database.from("watchlist").delete().in("code", removeCodes);
      if (del.error) throw del.error;
    }
    const up = await cloud.database.from("watchlist").upsert(unique, { onConflict: "code" });
    if (up.error) throw up.error;
    return unique.length;
  }

  // 搜索框加删自选同步到云数据库
  window.cloudToggleWatch = async function (code, add) {
    const session = await getActiveSession();
    if (!session || !session.user) { showGate(); return false; }
    if (add) {
      const r = { code, name: code, board: startsAny(code, ["300", "301"]) ? "创业板 20%" : "主板 10%", sync_source: "manual", updated_at: new Date().toISOString() };
      const res = await cloud.database.from("watchlist").upsert(r, { onConflict: "code" });
      if (res.error) throw res.error;
    } else {
      const res = await cloud.database.from("watchlist").delete().eq("code", code);
      if (res.error) throw res.error;
    }
    return true;
  };

  // ---------- 启动（等待 DOM 与 startDashboard 定义完毕） ----------
  document.addEventListener("DOMContentLoaded", () => {
    bindAuthUI();
    restoreAuth();
  });
})();
