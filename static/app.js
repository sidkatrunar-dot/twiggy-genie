// Genie web client. Plain modules, no build step.
const $ = (id) => document.getElementById(id);
const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"];
const DIETS = { nonveg: "Everything", eggetarian: "Vegetarian + egg", veg: "Vegetarian", jain: "Jain" };
const STEPS = { PLACED: "Placed", ACCEPTED: "Accepted", PREPARING: "Being cooked", OUT_FOR_DELIVERY: "Out for delivery", DELIVERED: "Delivered" };
let user, conversation = null, busy = false, tracking = null;

// Every piece of server text goes through textContent, so it can never become markup.
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c != null));
  return node;
}
const show = (node, ...children) => node.replaceChildren(...children.filter((c) => c != null));
async function api(path, method = "GET", body) {
  const response = await fetch(path, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body && JSON.stringify(body) });
  const data = await response.json();
  if (!response.ok) throw Object.assign(new Error(data.message || "Something went wrong."), { status: response.status });
  return data;
}

// ---------- account ----------
function profileFields(p = {}) {
  const select = (name, options, value) => el("select", { name }, ...options.map(([v, t]) => el("option", { value: v, selected: v === value }, t)));
  return [
    el("label", {}, "Name", el("input", { name: "name", required: true, value: p.name || "" })),
    el("label", {}, "Delivery address", el("input", { name: "address", required: true, value: p.address || "" })),
    el("label", {}, "City", select("city", CITIES.map((c) => [c, c]), p.city)),
    el("label", {}, "What do you eat?", select("diet", Object.entries(DIETS), p.diet || "veg")),
    el("label", {}, "Allergies, separated by commas", el("input", { name: "allergens", placeholder: "peanut, dairy", value: (p.allergens || []).join(", ").replaceAll("_", " ") })),
    el("label", {}, "Usual budget (₹)", el("input", { name: "budget", type: "number", min: 1, max: 100000, required: true, value: p.budget || 500 })),
  ];
}
function readForm(form) {
  const data = Object.fromEntries(new FormData(form));
  if ("allergens" in data) data.allergens = data.allergens.split(",").map((s) => s.trim()).filter(Boolean);
  if ("budget" in data) data.budget = Number(data.budget);
  return data;
}
let signingUp = false;
$("auth-switch").onclick = () => {
  signingUp = !signingUp;
  $("signup-fields").hidden = !signingUp;
  $("signup-fields").replaceChildren(...(signingUp ? profileFields() : []));
  $("auth-title").textContent = signingUp ? "Create an account" : "Log in";
  $("auth-form").querySelector(".primary").textContent = signingUp ? "Create account" : "Log in";
  $("auth-switch").textContent = signingUp ? "Have an account? Log in" : "New here? Create an account";
};
$("auth-form").onsubmit = async (event) => {
  event.preventDefault();
  const error = $("auth-form").querySelector(".error");
  error.textContent = "";
  try { user = await api(signingUp ? "/api/auth/signup" : "/api/auth/login", "POST", readForm(event.target)); enter(); }
  catch (e) { error.textContent = e.message; }
};
$("logout").onclick = async () => { await api("/api/auth/logout", "POST"); location.reload(); };
$("profile").onclick = () => {
  const error = el("p", { className: "error" });
  const save = el("button", { className: "primary", type: "submit", value: "save" }, "Save profile");
  $("dialog-body").replaceChildren(el("h2", {}, "Your profile"), ...profileFields(user), error, el("div", { className: "row" }, el("button", { type: "button", onclick: () => $("dialog").close() }, "Close"), save));
  $("dialog").querySelector("form").onsubmit = async (event) => {
    event.preventDefault();
    try { user = await api("/api/me", "PATCH", readForm(event.target)); $("dialog").close(); refreshCart(); }
    catch (e) { error.textContent = e.message; }
  };
  $("dialog").showModal();
};
$("connect").onclick = async () => {
  const { token, url } = await api("/api/mcp-token", "POST");
  const config = JSON.stringify({ mcpServers: { twiggy: { url, headers: { Authorization: `Bearer ${token}` } } } }, null, 2);
  $("dialog-body").replaceChildren(el("h2", {}, "Order from another assistant"),
    el("p", {}, "Paste this into Cursor or any MCP client that takes a URL and headers. The token acts as you, so keep it private. It is shown once."),
    el("pre", {}, config),
    el("div", { className: "row" }, el("button", { type: "button", onclick: (e) => navigator.clipboard.writeText(config).then(() => (e.target.textContent = "Copied")) }, "Copy"), el("button", { className: "primary" }, "Done")));
  $("dialog").querySelector("form").onsubmit = null;
  $("dialog").showModal();
};

// ---------- chat ----------
function add(node) { $("log").append(node); $("log").scrollTop = $("log").scrollHeight; return node; }
function renderText(node, text) { // supports **bold** only
  node.replaceChildren(...text.split(/\*\*(.+?)\*\*/g).map((part, i) => (i % 2 ? el("strong", {}, part) : part)));
}
function newTrace() {
  const list = el("ol"), summary = el("summary", {}, "Working…");
  const node = el("details", { className: "trace" }, summary, list);
  let count = 0, line;
  return {
    node,
    start(e) { line = el("li", {}, el("code", {}, e.name), " " + JSON.stringify(e.args)); list.append(line); summary.textContent = `Using ${e.name}…`; },
    end(e) { count++; line.append(el("div", { className: e.ok ? "" : "bad" }, `${e.summary} (${e.ms} ms)`)); summary.textContent = `${count} tool call${count > 1 ? "s" : ""}`; },
  };
}
async function send(text) {
  if (busy || !text.trim()) return;
  busy = true; $("send").disabled = true; $("message").value = ""; $("chips").replaceChildren();
  document.querySelectorAll(".choices").forEach((n) => n.remove());
  add(el("div", { className: "me" }, text));
  const waiting = add(el("p", { className: "muted" }, "Genie is thinking…"));
  let trace, bubble, said = "", spoken = "", asked = false;
  try {
    const response = await fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message: text, conversation_id: conversation }) });
    if (!response.ok) throw new Error((await response.json()).message);
    for await (const e of readEvents(response.body)) {
      if (e.type === "conversation") conversation = e.id;
      if (e.type === "tool_start") { waiting.remove(); bubble = null; trace ||= newTrace(); if (!trace.node.isConnected) add(trace.node); trace.start(e); }
      if (e.type === "tool_end") { trace.end(e); if (e.name === "place_order" && e.ok) asked = e.summary.startsWith("NOT placed"); }
      if (e.type === "text") { waiting.remove(); if (!bubble) { bubble = add(el("div", { className: "genie" })); said = ""; } said += e.delta; spoken += e.delta; renderText(bubble, said); $("log").scrollTop = $("log").scrollHeight; }
      if (e.type === "cart") renderCart(e.cart);
      if (e.type === "preview") { asked = true; renderCart(e.preview.cart); }
      if (e.type === "order") track(e.order);
      if (e.type === "error") throw new Error(e.message);
    }
    if (asked) add(el("div", { className: "choices" }, el("button", { className: "primary", onclick: () => send("yes") }, "Yes, place it"), el("button", { onclick: () => send("no, wait") }, "Not yet")));
    speak(spoken);
  } catch (e) { add(el("p", { className: "error" }, e.message)); }
  waiting.remove(); busy = false; $("send").disabled = false; refreshCart();
}
async function* readEvents(stream) {
  const reader = stream.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    const lines = (buffer + value).split(/\r?\n/);
    buffer = lines.pop();
    for (const line of lines) if (line.startsWith("data:")) yield JSON.parse(line.slice(5));
  }
}
$("composer").onsubmit = (event) => { event.preventDefault(); send($("message").value); };
$("new-chat").onclick = () => { conversation = null; $("log").replaceChildren(); greet(); };

// ---------- cart and tracking ----------
function renderCart(cart) {
  if (!cart.items.length) return $("cart").replaceChildren(el("p", { className: "muted" }, "Nothing here yet. Tell Genie what you'd like."));
  const change = (item, quantity) => async () => {
    try { renderCart(await api("/api/cart", "POST", { dish_id: item.dish_id, quantity, mode: "set" })); } catch (e) { alert(e.message); }
  };
  show($("cart"),
    el("p", { className: "muted" }, `${cart.restaurant_name}, about ${cart.eta_minutes} min`),
    ...cart.items.map((i) => el("div", { className: "item" }, el("span", {}, i.name), el("span", {}, `₹${i.line_total}`),
      el("div", { className: "qty" },
        el("button", { ariaLabel: `One less ${i.name}`, onclick: change(i, i.quantity - 1) }, "−"), String(i.quantity),
        el("button", { ariaLabel: `One more ${i.name}`, onclick: change(i, i.quantity + 1) }, "+")))),
    el("div", { className: "total" }, el("span", {}, "Total"), el("span", {}, `₹${cart.total}`)),
    cart.over_budget ? el("p", { className: "warn" }, `Over your usual ₹${cart.budget}`) : null,
    el("button", { className: "primary", onclick: () => send("preview my order") }, "Review order"));
}
const refreshCart = async () => renderCart(await api("/api/cart"));

function track(order) {
  tracking?.close();
  renderOrder(order);
  let last = order.status;
  if (["DELIVERED", "CANCELLED"].includes(last)) return;
  tracking = new EventSource(`/api/orders/${order.order_id}/events`);
  tracking.onmessage = (event) => {
    const now = JSON.parse(event.data);
    renderOrder(now);
    if (now.status !== last) add(el("div", { className: "genie" }, `Your order from ${now.restaurant_name}: ${(STEPS[now.status] || "Cancelled").toLowerCase()}.`));
    last = now.status;
    if (["DELIVERED", "CANCELLED"].includes(last)) tracking.close();
  };
}
function renderOrder(order) {
  const names = Object.keys(STEPS), at = names.indexOf(order.status);
  show($("tracker"), el("h2", {}, "Latest order"), el("p", { className: "muted" }, `${order.restaurant_name}, ₹${order.total}`),
    order.status === "CANCELLED" ? el("p", { className: "warn" }, "Cancelled")
      : el("ul", { className: "steps" }, ...names.map((n, i) => el("li", { className: i < at ? "done" : i === at ? "done now" : "" }, STEPS[n]))),
    order.can_cancel ? el("button", { onclick: () => send("cancel my order") }, "Cancel order") : null);
}

// ---------- voice (browser speech APIs, shown only where supported) ----------
const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
if (Recognition) {
  $("mic").hidden = $("voice-options").hidden = false;
  $("mic").onclick = () => {
    const recognition = new Recognition();
    recognition.lang = $("lang").value;
    recognition.onstart = () => $("mic").classList.add("on");
    recognition.onend = () => $("mic").classList.remove("on");
    recognition.onresult = (event) => send(event.results[0][0].transcript);
    recognition.onerror = (event) => event.error === "not-allowed" && alert("Allow the microphone to speak your order.");
    speechSynthesis.cancel();
    recognition.start();
  };
}
function speak(text) {
  if (!$("speak").checked || !text) return;
  const utterance = new SpeechSynthesisUtterance(text.replace(/[*#]/g, "").replace(/₹/g, "rupees "));
  utterance.lang = $("lang").value;
  speechSynthesis.speak(utterance);
}

// ---------- start ----------
async function greet() {
  add(el("div", { className: "genie" }, `Hi ${user.name}! What would you like to eat?`));
  const { suggestions } = await api("/api/suggestions");
  $("chips").replaceChildren(...suggestions.map((s) => el("button", { onclick: () => send(s) }, s)));
}
async function enter() {
  $("auth").hidden = true; $("app").hidden = false;
  greet(); refreshCart();
  const [latest] = await api("/api/orders");
  if (latest) track(latest);
}
try { user = await api("/api/me"); enter(); } catch { $("auth").hidden = false; }
