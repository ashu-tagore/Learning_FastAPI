// Atlas's ready-made web interface. Plain JavaScript, no build step.
// It only talks to the Atlas API, on the same origin, with fetch() and one WebSocket.

// Tokens live in sessionStorage: they disappear when the tab closes. Any script running
// on this page could read them, which is why the page loads no third-party code (lesson 4.8).
const tokens = {
  get access() { return sessionStorage.getItem("atlas.access"); },
  get refresh() { return sessionStorage.getItem("atlas.refresh"); },
  save(pair) {
    sessionStorage.setItem("atlas.access", pair.access_token);
    sessionStorage.setItem("atlas.refresh", pair.refresh_token);
  },
  clear() {
    sessionStorage.removeItem("atlas.access");
    sessionStorage.removeItem("atlas.refresh");
  },
};

const $ = (selector) => document.querySelector(selector);

// Every API call goes through here: it adds the token, and on a 401 it tries one refresh.
async function api(path, options = {}, retried = false) {
  const headers = { ...(options.headers || {}) };
  if (tokens.access) headers.Authorization = `Bearer ${tokens.access}`;
  const response = await fetch(path, { ...options, headers });

  const mayRefresh = response.status === 401 && !retried && tokens.refresh;
  if (mayRefresh && (await refreshTokens())) return api(path, options, true);
  if (response.status === 204) return null;

  const body = await response.json();
  if (!response.ok) throw new Error(body.error ? body.error.message : `HTTP ${response.status}`);
  return body;
}

// A refresh token works once, and using it twice signs the person out everywhere. When
// several calls get a 401 together, they all wait for the same refresh.
let refreshing = null;

function refreshTokens() {
  refreshing ??= requestNewTokens().finally(() => {
    refreshing = null;
  });
  return refreshing;
}

async function requestNewTokens() {
  const response = await fetch("/auth/refresh", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh_token: tokens.refresh }),
  });
  if (!response.ok) {
    tokens.clear();
    return false;
  }
  tokens.save(await response.json());
  return true;
}

function show(message, element = $("#auth-message"), isError = false) {
  element.textContent = message;
  element.classList.toggle("error", isError);
}

// Snippets mark matches with [brackets]; turn them into <mark> without trusting any HTML.
function highlighted(snippet) {
  const fragment = document.createDocumentFragment();
  snippet.split(/(\[[^\]]+\])/).forEach((part) => {
    const isMatch = part.startsWith("[") && part.endsWith("]");
    const node = isMatch ? document.createElement("mark") : document.createTextNode(part);
    if (isMatch) node.textContent = part.slice(1, -1);
    fragment.append(node);
  });
  return fragment;
}

function hitItem(hit) {
  const item = document.createElement("li");
  const location = document.createElement("div");
  location.className = "location";
  location.textContent = `${hit.path}:${hit.start_line}-${hit.end_line}`;
  const snippet = document.createElement("div");
  snippet.className = "snippet";
  snippet.append(highlighted(hit.snippet));
  item.append(location, snippet);
  return item;
}

function issueItem(issue, savedIds) {
  const item = document.createElement("li");
  const link = document.createElement("a");
  link.href = issue.url;
  link.textContent = `#${issue.number} ${issue.title}`;
  link.target = "_blank";
  link.rel = "noopener";
  const meta = document.createElement("div");
  meta.className = "meta";
  meta.textContent = `${issue.labels.join(", ")} · opened ${issue.created_at.slice(0, 10)}`;

  const isSaved = savedIds.has(issue.id);
  const button = document.createElement("button");
  button.type = "button";
  button.className = "secondary";
  button.textContent = isSaved ? "Unsave" : "Save";
  button.addEventListener("click", async () => {
    await api(`/issues/${issue.id}/saved`, { method: isSaved ? "DELETE" : "PUT" });
    loadIssues(true);
  });
  const investigate = document.createElement("button");
  investigate.type = "button";
  investigate.className = "secondary";
  investigate.textContent = "Investigate";
  investigate.addEventListener("click", () =>
    startRun(issue.id).catch((error) => {
      meta.textContent = error.message;
    }),
  );
  item.append(link, " ", button, " ", investigate, meta);
  return item;
}

// ---------- Signing in ----------

$("#auth-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const action = event.submitter.dataset.action;
  const email = $("#email").value;
  const password = $("#password").value;
  try {
    if (action === "register") {
      await api("/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password }),
      });
    }
    // The login endpoint follows OAuth2: a form with "username" and "password".
    const form = new URLSearchParams({ username: email, password });
    tokens.save(await api("/auth/login", { method: "POST", body: form }));
    await start();
  } catch (error) {
    show(error.message, $("#auth-message"), true);
  }
});

$("#logout").addEventListener("click", async () => {
  if (tokens.refresh) {
    await api("/auth/logout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: tokens.refresh }),
    }).catch(() => {});
  }
  tokens.clear();
  location.reload();
});

// GitHub sign-in returns here with the tokens in the URL fragment, which no server sees.
function takeTokensFromFragment() {
  const fragment = new URLSearchParams(location.hash.slice(1));
  if (fragment.has("access_token")) {
    tokens.save({
      access_token: fragment.get("access_token"),
      refresh_token: fragment.get("refresh_token"),
    });
    history.replaceState(null, "", location.pathname);
  }
}

// ---------- Tabs ----------

document.querySelectorAll("[role=tab]").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll("[role=tab]").forEach((other) => {
      other.setAttribute("aria-selected", String(other === tab));
    });
    document.querySelectorAll("[data-panel]").forEach((panel) => {
      panel.hidden = panel.dataset.panel !== tab.dataset.tab;
    });
    if (tab.dataset.tab === "issues") loadIssues(true);
    if (tab.dataset.tab === "fits") loadFits();
    if (tab.dataset.tab === "saved") loadSaved();
    if (tab.dataset.tab === "runs") loadRuns();
    if (tab.dataset.tab === "usage") loadUsage();
  });
});

// ---------- Ask (Server-Sent Events over fetch) ----------

// EventSource, the browser's built-in SSE client, can only send GET requests without
// headers. /ask needs POST with a JSON body and a bearer token, so this reads the
// stream with fetch and splits it into events by hand: blank lines end an event, and
// each line inside is "field: value".
async function* serverSentEvents(response) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop(); // the last piece may be an event that hasn't fully arrived
    for (const block of blocks) {
      const fields = {};
      for (const line of block.split("\n")) {
        const isComment = line.startsWith(":"); // ": ping" keep-alives
        const separator = line.indexOf(": ");
        if (isComment || separator === -1) continue;
        fields[line.slice(0, separator)] = line.slice(separator + 2);
      }
      if (fields.event) yield { event: fields.event, id: fields.id, data: JSON.parse(fields.data) };
    }
  }
}

let conversationId = null;

// The answer's text with each [n] turned into a link to the cited lines. Built from text
// nodes, never innerHTML: the model's output is untrusted, like any user input.
function withCitationLinks(text, sources) {
  const urls = new Map(sources.map((source) => [source.number, source.url]));
  const fragment = document.createDocumentFragment();
  text.split(/(\[\d+\])/).forEach((part) => {
    const number = Number(part.slice(1, -1));
    const isCitation = /^\[\d+\]$/.test(part) && urls.get(number);
    if (!isCitation) {
      fragment.append(document.createTextNode(part));
      return;
    }
    const link = document.createElement("a");
    link.href = urls.get(number);
    link.textContent = part;
    link.target = "_blank";
    link.rel = "noopener";
    fragment.append(link);
  });
  return fragment;
}

function sourceItem(source) {
  const item = document.createElement("li");
  const label = `[${source.number}] ${source.path}:${source.start_line}-${source.end_line}`;
  const target = source.url ? document.createElement("a") : document.createElement("span");
  if (source.url) {
    target.href = source.url;
    target.target = "_blank";
    target.rel = "noopener";
  }
  target.textContent = source.symbol ? `${label} ${source.symbol}` : label;
  item.append(target);
  return item;
}

function feedbackButtons(messageId) {
  const box = document.createElement("div");
  box.className = "feedback";
  for (const rating of ["up", "down"]) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "secondary";
    button.textContent = rating === "up" ? "Helpful" : "Not helpful";
    button.addEventListener("click", async () => {
      await api(`/answers/${messageId}/feedback`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rating }),
      });
      box.textContent = "Thanks for the rating.";
    });
    box.append(button);
  }
  return box;
}

async function askQuestion(question) {
  const exchange = document.createElement("section");
  exchange.className = "exchange";
  const asked = document.createElement("p");
  asked.className = "question";
  asked.textContent = question;
  const answer = document.createElement("p");
  answer.className = "answer";
  answer.textContent = "Searching the code...";
  const sourcesList = document.createElement("ol");
  sourcesList.className = "sources";
  exchange.append(asked, answer, sourcesList);
  $("#exchanges").append(exchange);

  // Not through api(): that helper reads the whole body as JSON, and this body is a stream.
  // On a 401 it refreshes the token once, as api() does.
  const send = () =>
    fetch("/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${tokens.access}` },
      body: JSON.stringify({ question, conversation_id: conversationId }),
    });
  let response = await send();
  if (response.status === 401 && (await refreshTokens())) response = await send();
  if (!response.ok) {
    const body = await response.json();
    answer.textContent = body.error ? body.error.message : `HTTP ${response.status}`;
    return;
  }

  let sources = [];
  let text = "";
  for await (const { event, data } of serverSentEvents(response)) {
    if (event === "sources") {
      sources = data;
      sourcesList.replaceChildren(...sources.map(sourceItem));
      answer.textContent = sources.length ? "Reading the sources..." : "";
    } else if (event === "delta") {
      text += data.text;
      answer.textContent = text; // plain text while it streams; links once it's complete
    } else if (event === "done") {
      answer.replaceChildren(withCitationLinks(text, sources));
      if (data.invalid_citations.length) {
        const warning = document.createElement("p");
        warning.className = "message error";
        warning.textContent = `This answer cites sources that don't exist: ${data.invalid_citations.join(", ")}.`;
        exchange.append(warning);
      }
      conversationId = data.conversation_id;
      $("#new-conversation").hidden = false;
      exchange.append(feedbackButtons(data.message_id));
    } else if (event === "error") {
      answer.textContent = data.message;
      answer.classList.add("error");
    }
  }
}

$("#ask-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const question = $("#question").value.trim();
  if (!question) return;
  $("#question").value = "";
  await askQuestion(question);
});

$("#new-conversation").addEventListener("click", () => {
  conversationId = null;
  $("#exchanges").replaceChildren();
  $("#new-conversation").hidden = true;
});

// How old the code is that answers come from. The commit alone wouldn't tell: a quiet project
// and a broken sync look the same.
async function showFreshness() {
  const repos = (await api("/repos")).filter((repo) => repo.indexed_commit);
  const lines = repos.map((repo) => {
    const checked = repo.code_synced_at ? `last checked ${timeAgo(repo.code_synced_at)}` : "never checked";
    return `${repo.full_name} at commit ${repo.indexed_commit.slice(0, 7)}, ${checked}`;
  });
  $("#freshness").textContent = lines.join(" · ");
}

function timeAgo(moment) {
  const minutes = Math.round((Date.now() - new Date(moment)) / 60_000);
  const inWords = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
  if (minutes < 60) return inWords.format(-minutes, "minute");
  if (minutes < 48 * 60) return inWords.format(-Math.round(minutes / 60), "hour");
  return inWords.format(-Math.round(minutes / 60 / 24), "day");
}

// ---------- Search (offset pagination) ----------

let searchOffset = 0;

async function runSearch(fromStart) {
  if (fromStart) {
    searchOffset = 0;
    $("#hits").replaceChildren();
  }
  const query = new URLSearchParams({ q: $("#query").value, offset: searchOffset, limit: 10 });
  const page = await api(`/search?${query}`);
  page.items.forEach((hit) => $("#hits").append(hitItem(hit)));
  searchOffset = page.next_offset ?? searchOffset;
  $("#more-hits").hidden = page.next_offset === null;
}

$("#search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  runSearch(true);
});
$("#more-hits").addEventListener("click", () => runSearch(false));

// ---------- Search as you type (WebSocket) ----------

let socket = null;

$("#live").addEventListener("change", (event) => {
  if (!event.target.checked) {
    socket?.close();
    socket = null;
    return;
  }
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  socket = new WebSocket(`${scheme}://${location.host}/search/live`);
  socket.addEventListener("message", (message) => {
    const reply = JSON.parse(message.data);
    const isCurrent = reply.query === $("#query").value.trim();
    if (!isCurrent) return; // an older query's answer arrived late: ignore it
    $("#hits").replaceChildren(...reply.items.map(hitItem));
    $("#more-hits").hidden = true;
  });
});

$("#query").addEventListener("input", () => {
  const isOpen = socket && socket.readyState === WebSocket.OPEN;
  if (isOpen) socket.send($("#query").value);
});

// ---------- Issues (cursor pagination) ----------

let issuesCursor = null;
// Two loads can overlap (open the tab, then change the label). Only the newest may draw.
let issuesLoad = 0;

async function savedIssueIds() {
  const saved = await api("/users/me/saved-issues");
  return new Set(saved.map((issue) => issue.id));
}

async function loadIssues(fromStart) {
  const thisLoad = ++issuesLoad;
  if (fromStart) issuesCursor = null;
  const query = new URLSearchParams({ limit: 20 });
  const label = $("#label").value.trim();
  if (label) query.set("label", label);
  if (issuesCursor) query.set("cursor", issuesCursor);

  const [page, savedIds] = await Promise.all([api(`/issues?${query}`), savedIssueIds()]);
  const isStale = thisLoad !== issuesLoad;
  if (isStale) return;
  const items = page.items.map((issue) => issueItem(issue, savedIds));
  if (fromStart) $("#issues").replaceChildren(...items);
  else $("#issues").append(...items);
  issuesCursor = page.next_cursor;
  $("#more-issues").hidden = page.next_cursor === null;
}

$("#label").addEventListener("change", () => loadIssues(true));
$("#more-issues").addEventListener("click", () => loadIssues(false));

async function loadSaved() {
  const saved = await api("/users/me/saved-issues");
  const ids = new Set(saved.map((issue) => issue.id));
  $("#saved").replaceChildren(...saved.map((issue) => issueItem(issue, ids)));
  if (saved.length === 0) $("#saved").textContent = "Nothing saved yet.";
}

// ---------- For you: issues scored against my profile ----------

function fitItem(fit, savedIds) {
  const item = issueItem(fit.issue, savedIds);
  const score = document.createElement("strong");
  score.textContent = `${fit.score}/5 `;
  item.prepend(score);
  // The model's words: text nodes, like every text Atlas didn't write itself.
  const why = document.createElement("p");
  why.textContent = fit.reasons.join("; ");
  const start = document.createElement("p");
  start.textContent = `Start with: ${fit.first_step}`;
  item.append(why, start);
  return item;
}

async function loadFits() {
  const [fits, savedIds] = await Promise.all([api("/users/me/fits"), savedIssueIds()]);
  $("#fits").replaceChildren(...fits.map((fit) => fitItem(fit, savedIds)));
  if (fits.length === 0) {
    $("#fits").textContent =
      "Nothing yet. Describe your skills in the Profile tab; scores follow within the hour.";
  }
}

// ---------- Runs: watch an agent, then decide ----------

let shownRun = null;
// Aborted when another run is opened, so that two streams never write into one list.
let watching = null;

const RUN_ACTIONS = {
  pause: ["queued", "running"],
  resume: ["paused"],
  cancel: ["queued", "running", "paused", "waiting_approval"],
};
const STILL_WORKING = ["queued", "running", "paused"];

async function startRun(issueId) {
  const run = await api("/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ issue_id: issueId }),
  });
  $('[data-tab="runs"]').click();
  openRun(run);
}

async function loadRuns() {
  const runs = await api("/runs");
  const items = runs.map((run) => {
    const item = document.createElement("li");
    const open = document.createElement("button");
    open.type = "button";
    open.className = "secondary";
    open.textContent = `#${run.issue_number} ${run.issue_title}`;
    open.addEventListener("click", () => openRun(run));
    item.append(open, ` ${run.status.replaceAll("_", " ")}`);
    return item;
  });
  $("#runs").replaceChildren(...items);
  if (items.length === 0) $("#runs").textContent = "No runs yet. Choose an issue and press Investigate.";
}

// Everything in a step was written by a model or comes from a strangers' code: text only.
function stepItem(step) {
  const item = document.createElement("li");
  const details = document.createElement("details");
  const summary = document.createElement("summary");
  const asked = (step.tool_calls ?? []).map((call) => call.name).join(", ");
  const names = {
    task: "The issue",
    model: asked ? `The model asks for ${asked}` : "The model says",
    tool: `Result of ${step.tool_name}`,
    reminder: "Atlas reminds it to finish",
  };
  summary.textContent = names[step.kind];
  const text = document.createElement("pre");
  const args = step.arguments ? `${JSON.stringify(step.arguments, null, 2)}\n\n` : "";
  text.textContent = args + step.content;
  details.append(summary, text);
  item.append(details);
  item.classList.toggle("error", step.is_error);
  return item;
}

async function showRun(run) {
  shownRun = run;
  const reason = run.reason ? `: ${run.reason}` : "";
  $("#run-status").textContent = `${run.status.replaceAll("_", " ")}${reason}`;
  document.querySelectorAll("[data-run-action]").forEach((button) => {
    button.hidden = !RUN_ACTIONS[button.dataset.runAction].includes(run.status);
  });
  $("#approve-form").hidden = run.status !== "waiting_approval";
  $("#download-brief").hidden = run.status !== "done";
  $("#brief").hidden = run.brief_id === null;
  if (run.brief_id !== null) $("#brief").textContent = (await api(`/briefs/${run.brief_id}`)).markdown;
}

async function openRun(run) {
  watching?.abort();
  watching = new AbortController();
  const { signal } = watching;
  $("#run").hidden = false;
  $("#run-title").textContent = `#${run.issue_number} ${run.issue_title}`;
  $("#run-message").textContent = "";
  $("#explanation").value = "";
  $("#steps").replaceChildren();
  await showRun(run);

  // The stream ends after a while, or when the connection breaks. Go on from the last step.
  let lastStep = -1;
  while (!signal.aborted) {
    try {
      const send = () =>
        fetch(`/runs/${run.id}/events`, {
          headers: { Authorization: `Bearer ${tokens.access}`, "Last-Event-ID": lastStep },
          signal,
        });
      let response = await send();
      if (response.status === 401 && (await refreshTokens())) response = await send();
      if (!response.ok) return;
      for await (const { event, id, data } of serverSentEvents(response)) {
        if (event === "step") {
          lastStep = id;
          $("#steps").append(stepItem(data));
        } else {
          await showRun(data);
        }
      }
      const isOver = !STILL_WORKING.includes(shownRun.status);
      if (isOver) return loadRuns();
    } catch (error) {
      if (signal.aborted) return;
    }
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
}

async function decide(action, body) {
  try {
    await showRun(
      await api(`/runs/${shownRun.id}/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }),
    );
    show("", $("#run-message"));
    loadRuns();
  } catch (error) {
    show(error.message, $("#run-message"), true);
  }
}

document.querySelectorAll("[data-run-action]").forEach((button) => {
  button.addEventListener("click", async () => {
    await decide(button.dataset.runAction, {});
    // A resumed run goes on, and its stream may have ended meanwhile.
    if (button.dataset.runAction === "resume") openRun(shownRun);
  });
});

$("#approve-form").addEventListener("submit", (event) => {
  event.preventDefault();
  decide("approve", { explanation: $("#explanation").value });
});
$("#reject").addEventListener("click", () => decide("reject", {}));

$("#download-brief").addEventListener("click", () => {
  // Made from the text on the page: a plain link couldn't send the token.
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([$("#brief").textContent], { type: "text/markdown" }));
  link.download = `issue-${shownRun.issue_number}-brief.md`;
  link.click();
  URL.revokeObjectURL(link.href);
});

// ---------- Usage ----------

// Costs arrive as text, so that no digit is lost. They are only shown here, never added up.
function dollars(cost) {
  if (cost === null) return "unknown";
  return Number(cost) === 0 ? "$0" : `$${Number(cost).toFixed(4)}`;
}

function usageRow(row) {
  const cells = [
    row.day,
    row.purpose,
    row.calls.toLocaleString("en"),
    row.input_tokens.toLocaleString("en"),
    row.output_tokens.toLocaleString("en"),
    dollars(row.cost_usd),
  ];
  const line = document.createElement("tr");
  for (const text of cells) {
    const cell = document.createElement("td");
    cell.textContent = text;
    line.append(cell);
  }
  return line;
}

async function loadUsage() {
  const usage = await api("/usage");
  const spent = `Today: ${dollars(usage.cost_today_usd)}`;
  const hasLimit = usage.daily_limit_usd !== null;
  $("#usage-today").textContent = hasLimit
    ? `${spent} of $${usage.daily_limit_usd}. The day ends at midnight UTC.`
    : `${spent}. There is no daily limit.`;
  $("#usage-rows").replaceChildren(...usage.days.map(usageRow));
}

// ---------- Profile ----------

$("#profile-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  await api("/users/me", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      skills_profile: $("#skills").value,
      email_when_ready: $("#email-when-ready").checked,
    }),
  });
  show("Saved.", $("#profile-message"));
});

// ---------- Start ----------

async function start() {
  takeTokensFromFragment();
  if (!tokens.access) return;
  try {
    const me = await api("/users/me");
    $("#who").textContent = me.email || `@${me.github_login}`;
    $("#skills").value = me.skills_profile;
    $("#email-when-ready").checked = me.email_when_ready;
    $("#signin").hidden = true;
    $("#app").hidden = false;
    $("#account").hidden = false;
    showFreshness().catch(() => {}); // a missing line must not sign anybody out
  } catch {
    tokens.clear();
  }
}

start();
