const $ = (id) => document.getElementById(id);
let base = "";
let ws = null;
let samples = [];
let timer = null;

const storage = sessionStorage;

function normalize() {
  const endpoint = $("endpoint").value.trim().replace(/\/+$/, "");
  $("endpoint").value = endpoint;
  if (!$("wsEndpoint").value.trim() && endpoint) {
    $("wsEndpoint").value = endpoint.replace(/^http/, "ws") + "/ws";
  }
}

function save() {
  if (!$('remember').checked) {
    storage.removeItem("syj.endpoint");
    storage.removeItem("syj.ws");
    storage.removeItem("syj.secret");
    return;
  }
  storage.setItem("syj.endpoint", $("endpoint").value.trim());
  storage.setItem("syj.ws", $("wsEndpoint").value.trim());
  storage.setItem("syj.secret", $("secret").value);
}

function load() {
  const endpoint = storage.getItem("syj.endpoint");
  if (endpoint) {
    $("endpoint").value = endpoint;
    $("wsEndpoint").value = storage.getItem("syj.ws") || "";
    $("secret").value = storage.getItem("syj.secret") || "";
    $("remember").checked = true;
    return;
  }

  if (location.hostname === "shalimoosavi.github.io") {
    $("endpoint").value = "http://127.0.0.1:8081";
    $("wsEndpoint").value = "ws://127.0.0.1:8081/ws";
    $("msg").textContent =
      "Pages mode: configure SYJ_WEB_ALLOWED_ORIGINS on the local node and connect to 127.0.0.1:8081.";
    return;
  }

  $("endpoint").value =
    location.protocol === "file:" ? "http://127.0.0.1:8081" : location.origin;
  $("wsEndpoint").value =
    location.protocol === "https:"
      ? `wss://${location.host}/ws`
      : `ws://${location.host}/ws`;
}

function setConn(on) {
  $("conn").textContent = on ? "ONLINE" : "OFFLINE";
  $("conn").className = `badge ${on ? "online" : "offline"}`;
}

async function get(path) {
  const response = await fetch(base + path, { cache: "no-store" });
  if (!response.ok) throw Error(response.status);
  return response.json();
}

function show(id, value) {
  $(id).textContent = value == null ? "—" : value;
}

function telemetry(t) {
  show("hashrate", t.hashrate_hps == null ? "—" : Number(t.hashrate_hps).toFixed(2));
  show("workers", t.active_worker_threads);
  show("accepted", t.accepted_shares);
  show("rejected", t.rejected_shares);
  show("miner", t.miner_state);
  show("operational", t.operational_state);
  show("stratum", t.stratum_state);
  show("gate", t.execution_policy_authorized === false ? "FAIL-CLOSED" : "AUTHORIZED");
  show("lease", t.active_lease ? String(t.lease_owner) : "NONE");
  show("voltage", t.voltage_v == null ? "—" : `${t.voltage_v} V`);
  show("current", t.current_a == null ? "—" : `${t.current_a} A`);
  show("wattage", t.wattage_w == null ? "—" : `${t.wattage_w} W`);
  show("latency", t.socket_latency_ms == null ? "—" : `${t.socket_latency_ms} ms`);
  show("reconnects", t.reconnects);
  if (Number.isFinite(t.hashrate_hps)) {
    samples.push(Number(t.hashrate_hps));
    if (samples.length > 60) samples.shift();
    draw();
  }
}

async function refresh() {
  try {
    const [policy, telemetryData, fleet, pool, lease, audit] = await Promise.all([
      get("/api/v1/control/policy"),
      get("/api/v1/telemetry"),
      get("/api/v1/fleet"),
      get("/api/v1/pool"),
      get("/api/v1/lease"),
      get("/api/v1/audit"),
    ]);
    $("policy").textContent = JSON.stringify(policy, null, 2);
    $("fleet").textContent = JSON.stringify(fleet, null, 2);
    $("pool").textContent = JSON.stringify(pool, null, 2);
    $("lease").textContent = JSON.stringify(lease, null, 2);
    $("audit").textContent = JSON.stringify(audit, null, 2);
    telemetry(telemetryData);
    setConn(true);
  } catch (error) {
    setConn(false);
    $("msg").textContent = `Connection error: ${error.message}`;
  }
}

function draw() {
  const canvas = $("chart");
  const context = canvas.getContext("2d");
  const width = canvas.width;
  const height = canvas.height;
  context.clearRect(0, 0, width, height);
  context.strokeStyle = "#1d2a2f";
  for (let i = 1; i < 5; i += 1) {
    context.beginPath();
    context.moveTo(0, (height * i) / 5);
    context.lineTo(width, (height * i) / 5);
    context.stroke();
  }
  if (samples.length < 2) return;
  const max = Math.max(1, ...samples);
  const min = Math.min(0, ...samples);
  context.strokeStyle = "#58d68d";
  context.lineWidth = 2;
  context.beginPath();
  samples.forEach((value, index) => {
    const px = (index * (width - 20)) / (samples.length - 1) + 10;
    const py = height - 10 - ((value - min) / (max - min || 1)) * (height - 20);
    if (index) context.lineTo(px, py);
    else context.moveTo(px, py);
  });
  context.stroke();
}

async function connect() {
  normalize();
  save();
  base = $("endpoint").value.trim().replace(/\/+$/, "");
  await refresh();
  if (timer) clearInterval(timer);
  timer = setInterval(refresh, 3000);
  try {
    const endpoint = $("wsEndpoint").value.trim();
    ws = new WebSocket(endpoint);
    ws.onopen = () => setConn(true);
    ws.onmessage = (event) => {
      try {
        const message = JSON.parse(event.data);
        if (message.type === "telemetry") telemetry(message.data);
      } catch {
        // Ignore malformed frames; the REST poll remains authoritative.
      }
    };
  } catch {
    // REST telemetry remains available when WebSocket is unavailable.
  }
}

function disconnect() {
  if (timer) clearInterval(timer);
  if (ws) ws.close();
  setConn(false);
}

function canonical(value) {
  return JSON.stringify(value, Object.keys(value).sort());
}

async function hmac(secret, data) {
  const encoder = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw",
    encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const bytes = await crypto.subtle.sign("HMAC", key, encoder.encode(data));
  return [...new Uint8Array(bytes)]
    .map((value) => value.toString(16).padStart(2, "0"))
    .join("");
}

async function control(name) {
  const params = name === "throttle" ? { threads: 1 } : name === "handoff" ? { target_node: "pc" } : {};
  const method = {
    start: "miner.start",
    stop: "miner.stop",
    throttle: "worker.throttle",
    handoff: "lease.handoff",
  }[name];
  const nonce = crypto.randomUUID();
  const envelope = {
    jsonrpc: "2.0",
    id: nonce,
    method,
    params,
    nonce,
    timestamp: Math.floor(Date.now() / 1000),
  };
  if (!$("secret").value) {
    $("msg").textContent = "Operator secret required for HMAC control.";
    return;
  }
  const signature = await hmac($("secret").value, canonical(envelope));
  envelope.signature = signature;
  try {
    const response = await fetch(`${base}/api/v1/control/${name}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-SYJ-Request": JSON.stringify(envelope),
        "X-SYJ-HMAC": signature,
      },
      body: JSON.stringify(params),
    });
    $("msg").textContent = (await response.text()).slice(0, 500);
    await refresh();
  } catch (error) {
    $("msg").textContent = error.message;
  }
}

$("connect").onclick = connect;
$("disconnect").onclick = disconnect;
$("remember").onchange = save;
document.querySelectorAll("[data-control]").forEach((button) => {
  button.onclick = () => control(button.dataset.control);
});
load();
draw();
