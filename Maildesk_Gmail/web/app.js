"use strict";

const paths = {
  inbox: '<path d="M4 4h16l2 10v5H2v-5z"/><path d="M2 14h6l2 2h4l2-2h6"/>',
  mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m4 8 8 5 8-5"/>',
  key: '<path d="M15.5 14a5.5 5.5 0 1 0-5.1-7.6 5.4 5.4 0 0 0-.3 3.7L3 17.2V21h3.8l2-2H11v-2.2l2.8-2.9c.5.1 1.1.1 1.7.1Z"/><path d="M16 7.5h.01"/>',
  link: '<path d="M10 13a4 4 0 0 0 6 .4l4-4a4 4 0 1 0-5.7-5.7l-2.1 2.1"/><path d="M14 11a4 4 0 0 0-6-.4l-4 4a4 4 0 0 0 5.7 5.7l2.1-2.1"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  refresh: '<path d="M20 7v5h-5M4 17v-5h5"/><path d="M5.4 8.5a7 7 0 0 1 11.8-2.1L20 12M4 12l2.8 5.6a7 7 0 0 0 11.8-2.1"/>',
  layers: '<rect x="4" y="4" width="12" height="12" rx="2"/><path d="M8 20h10a2 2 0 0 0 2-2V8"/>',
  checkCircle: '<circle cx="12" cy="12" r="9"/><path d="m8.5 12 2.4 2.4 4.6-4.6"/>',
  check: '<path d="m5 12 4 4L19 6"/>',
  search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4 4"/>',
  shield: '<path d="M12 22s7-4 7-10V5l-7-3-7 3v7c0 6 7 10 7 10z"/><path d="m9 12 2 2 4-4"/>',
  x: '<path d="m6 6 12 12M18 6 6 18"/>',
  copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 4H6a2 2 0 0 0-2 2v10"/>',
  external: '<path d="M13 4h7v7m0-7-9 9"/><path d="M17 13v6a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V8a1 1 0 0 1 1-1h6"/>',
  more: '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
  upload: '<path d="M12 15V4m-4 4 4-4 4 4M4 15v4h16v-4"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3m0 14v3M2 12h3m14 0h3M5 5l2 2m10 10 2 2M5 19l2-2M17 7l2-2"/><circle cx="12" cy="12" r="7"/>'
};

const $ = (id) => document.getElementById(id);
const numberFormat = new Intl.NumberFormat();
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const ui = { data: null, account: null, filter: "all", query: "", limit: 25, pending: new Set(), toastTimer: null };

function svg(name) {
  return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + paths[name] + '</svg>';
}

function node(tag, className, content) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (content !== undefined) element.textContent = content;
  return element;
}

function icon(name) {
  const element = node("span");
  element.dataset.icon = name;
  element.innerHTML = svg(name);
  return element;
}

function button(label, className, onClick, iconName) {
  const element = node("button", className);
  element.type = "button";
  if (iconName) element.append(icon(iconName));
  if (className.includes("icon-button")) {
    element.title = label;
    element.setAttribute("aria-label", label);
  } else {
    element.append(document.createTextNode(label));
  }
  element.addEventListener("click", onClick);
  return element;
}

function relativeTime(iso) {
  const minutes = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 60000));
  if (minutes < 1) return "Just now";
  if (minutes < 60) return minutes + "m ago";
  if (minutes < 1440) return Math.floor(minutes / 60) + "h ago";
  if (minutes < 10080) return Math.floor(minutes / 1440) + "d ago";
  return new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" }).format(new Date(iso));
}

function displayed() {
  return { accounts: ui.data?.accounts || [], messages: ui.data?.messages || [] };
}

async function api(path, data, signal) {
  const options = { headers: { "X-Maildesk": "1" }, cache: "no-store", signal };
  if (data !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(data);
  }
  let response;
  try {
    response = await (window.maildeskFetch || fetch)("./api/" + path, options);
  } catch {
    throw new Error("Could not reach Maildesk. Check that the reader is still running.");
  }
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || "Something went wrong.");
  return payload;
}

let stateRequest = 0;
async function pull(force = false) {
  const request = ++stateRequest;
  const data = await api("state");
  if (request !== stateRequest) return;
  const changed = force || !ui.data || data.revision !== ui.data.revision;
  ui.data = data;
  if (changed) {
    if (!displayed().accounts.some((account) => account.id === ui.account)) ui.account = null;
    render();
  }
}

function toast(message) {
  window.clearTimeout(ui.toastTimer);
  $("toast").hidden = false;
  $("toast").textContent = message;
  ui.toastTimer = window.setTimeout(() => { $("toast").hidden = true; }, 4700);
}

function avatar(text, number) {
  const initials = text.split(/[ ._-]+/).filter(Boolean).slice(0, 2).map((part) => part[0]).join("");
  return node("span", "avatar v" + (number % 4), initials.toUpperCase());
}

function selectView(filter, account = ui.account) {
  ui.filter = filter;
  ui.account = account;
  ui.limit = 25;
  render();
}

const accountRemoval = new AccountRemoval(
  (ids) => api("remove_accounts", { accountIds: ids }),
  (count) => {
    toast("Removed " + count + (count === 1 ? " account" : " accounts"));
    pull(true).catch((error) => toast(error.message));
  }
);

function renderAccounts(accounts) {
  const list = $("account-list");
  const activeId = document.activeElement?.dataset.focus;
  list.replaceChildren();
  accountRemoval.beginRows(accounts);
  if (!accounts.length) {
    list.append(node("p", "account-empty", "No accounts connected"));
    accountRemoval.update();
    return;
  }
  accounts.forEach((account, index) => {
    const row = node("div", "account");
    const select = button("", "account-select", () => selectView(ui.filter, ui.account === account.id ? null : account.id));
    select.title = account.email;
    select.dataset.focus = "select-" + account.id;
    select.setAttribute("aria-pressed", String(ui.account === account.id));
    select.append(avatar(account.email.split("@")[0], index));
    const details = node("span", "account-copy");
    const status = node("small");
    const dot = node("i", "dot " + account.status);
    const statusText = {
      ok: account.messageCount + (account.messageCount === 1 ? " message" : " messages"),
      syncing: "Syncing…",
      error: "Sync error",
      ready: "Waiting to sync"
    };
    status.append(dot, document.createTextNode(statusText[account.status]));
    if (account.error) status.title = account.error;
    details.append(node("strong", "", account.email), status);
    select.append(details);
    const refreshing = ui.pending.has(account.id) || account.status === "syncing";
    const refresh = button("Refresh " + account.email, "icon-button account-refresh" + (refreshing ? " spinning" : ""),
      () => sync(account.id), "refresh");
    refresh.dataset.focus = "refresh-" + account.id;
    refresh.disabled = refreshing;
    const copy = button("Copy email address " + account.email, "icon-button account-copy-address",
      (event) => copyText(account.email, event.currentTarget, "Email address"), "copy");
    copy.dataset.focus = "copy-" + account.id;
    const manage = button("Manage " + account.email, "icon-button account-manage", () => manageAccount(account), "more");
    manage.dataset.focus = "manage-" + account.id;
    row.append(accountRemoval.checkbox(account), select, copy, refresh, manage);
    list.append(row);
  });
  accountRemoval.update();
  if (activeId) {
    const next = [...list.querySelectorAll("[data-focus]")].find((element) => element.dataset.focus === activeId);
    if (next && !next.disabled) next.focus({ preventScroll: true });
  }
}

function render() {
  const { accounts, messages } = displayed();
  const pending = ui.pending.has("all") || (accounts.length > 0 && accounts.every((account) => account.status === "syncing"));
  const checking = accounts.some((account) => account.status === "syncing");
  const errors = accounts.filter((account) => account.status === "error").length;
  const selected = accounts.find((account) => account.id === ui.account);
  const scoped = selected ? messages.filter((message) => message.accountId === selected.id) : messages;
  const codeCount = scoped.filter((message) => message.codes.length).length;
  const linkCount = scoped.filter((message) => message.links.length).length;
  const connected = accounts.filter((account) => account.status === "ok").length;

  $("mode-dot").className = "dot " + (errors ? "error" : connected ? "ok" : "");
  $("mode-label").textContent = errors ? errors + (errors === 1 ? " account needs attention" : " accounts need attention") :
    checking ? "Checking inboxes" : "Local Gmail reader";
  const titles = { all: "Unified inbox", codes: "Verification codes", links: "Verification links" };
  const descriptions = {
    all: "Read mail from all your Gmail accounts in one place.",
    codes: "Find and copy one-time codes from your recent mail.",
    links: "Find sign-in, confirmation, and verification links."
  };
  $("page-title").textContent = titles[ui.filter];
  $("page-description").textContent = selected ? selected.email : descriptions[ui.filter];
  $("sync-button").disabled = pending || !accounts.length;
  $("sync-button").classList.toggle("spinning", pending);
  $("sync-label").textContent = pending ? "Syncing…" : "Sync all";
  $("stat-accounts").textContent = numberFormat.format(accounts.length);
  $("stat-connected").textContent = numberFormat.format(connected);
  $("stat-messages").textContent = numberFormat.format(messages.length);
  const itemCount = messages.reduce((total, message) => total + message.codes.length + message.links.length, 0);
  $("stat-verifications").textContent = numberFormat.format(itemCount);
  $("nav-all").textContent = numberFormat.format(messages.length);
  $("nav-codes").textContent = numberFormat.format(codeCount);
  $("nav-links").textContent = numberFormat.format(linkCount);
  document.querySelectorAll("[data-filter]").forEach((element) => {
    if (element.dataset.filter === ui.filter) element.setAttribute("aria-current", "page");
    else element.removeAttribute("aria-current");
  });
  renderAccounts(accounts);
  renderFeed(scoped, accounts);
  let syncStatus = "";
  if (accounts.length) {
    syncStatus = ui.data?.lastSync ? "Last synced " + relativeTime(ui.data.lastSync).toLowerCase() + " · Latest 10 messages per account" :
      "Latest 10 messages per account · Auto-sync is on";
  }
  $("sync-status").textContent = syncStatus;
}

function renderFeed(scoped, accounts) {
  const messages = scoped.filter((message) => {
    if (ui.filter === "codes" && !message.codes.length) return false;
    if (ui.filter === "links" && !message.links.length) return false;
    if (!ui.query) return true;
    const account = accounts.find((item) => item.id === message.accountId);
    const fields = [account?.email, message.sender, message.senderEmail, message.subject, message.preview, ...message.codes, ...message.links];
    return fields.some((field) => field?.toLowerCase().includes(ui.query));
  });
  $("feed-title").textContent = ui.filter === "all" ? "Recent messages" : ui.filter === "codes" ? "Messages with codes" : "Messages with links";
  $("message-count").textContent = numberFormat.format(messages.length);
  $("more-button").hidden = messages.length <= ui.limit;
  $("messages").replaceChildren();
  if (!messages.length) {
    renderEmpty(accounts);
  } else {
    for (const message of messages.slice(0, ui.limit)) $("messages").append(messageRow(message, accounts));
  }
}

function renderEmpty(accounts) {
  const empty = node("div", "empty");
  empty.append(icon("inbox"));
  const title = !accounts.length ? "Connect your first Gmail account" :
    ui.query ? "No matching messages" : ui.filter !== "all" ? "No verification messages in this view" : "No recent messages";
  const description = !accounts.length ?
    "Import your accounts to start reading mail." : ui.query ? "Try another search." :
    ui.filter !== "all" ? "New matches will appear here after your next sync." : "Refresh a Gmail account to check for new mail.";
  empty.append(node("h3", "", title), node("p", "", description));
  if (!accounts.length) {
    empty.append(button("Add accounts", "button primary", () => showImport(), "plus"));
  }
  $("messages").append(empty);
}

function messageRow(message, accounts) {
  const row = node("article", "message");
  const index = accounts.findIndex((item) => item.id === message.accountId);
  const account = accounts[index];
  const open = button("", "message-line", () => openReader(message, account));
  open.setAttribute("aria-label", "Read " + message.subject);
  const text = node("span", "message-text");
  const meta = node("span", "message-meta");
  meta.append(node("span", "sender", message.sender));
  if (account) meta.append(node("span", "account-tag", account.email));
  const subject = node("strong", "subject", message.subject);
  subject.title = message.subject;
  text.append(meta, subject, node("span", "preview", message.preview || "Open to view the message"));
  open.append(avatar(message.sender, Math.max(0, index)), text);
  row.append(open);
  const verifications = node("div", "verifications");
  if (message.codes.length && ui.filter !== "links") verifications.append(verification("code", message.codes[0]));
  if (message.links.length && ui.filter !== "codes") verifications.append(verification("link", message.links[0]));
  if (verifications.childElementCount) row.append(verifications);
  const time = node("time", "", relativeTime(message.received));
  time.dateTime = message.received;
  time.title = dateFormat.format(new Date(message.received));
  row.append(time);
  return row;
}

function verification(type, value) {
  const isLink = type === "link";
  let link;
  if (isLink) {
    try { link = new URL(value); } catch { return node("span"); }
    if (link.protocol !== "https:" || link.username || link.password) return node("span");
  }
  const box = node("div", "verification " + type);
  const label = node("div", "verification-label");
  label.append(icon(isLink ? "link" : "key"), document.createTextNode(isLink ? "Verification link" : "Verification code"));
  const content = node("div", "verification-value");
  const display = node("strong", "", isLink ? link.hostname : value);
  display.title = value;
  const actions = node("div", "verification-actions");
  actions.append(button(isLink ? "Copy verification link" : "Copy verification code", "icon-button", (event) => {
    copyText(value, event.currentTarget, isLink ? "Verification link" : "Verification code");
  }, "copy"));
  if (isLink) {
    const open = node("a", "icon-button");
    open.href = link.href;
    open.target = "_blank";
    open.rel = "noopener noreferrer";
    open.title = "Open verification link on " + link.hostname + " in a new tab";
    open.setAttribute("aria-label", open.title);
    open.append(icon("external"));
    actions.append(open);
  }
  content.append(display, actions);
  box.append(label, content);
  return box;
}

async function copyText(value, control, label) {
  try {
    if (navigator.clipboard) {
      await navigator.clipboard.writeText(value);
    } else {
      const field = node("textarea");
      field.value = value;
      (control.closest("dialog") || document.body).append(field);
      field.select();
      const copied = document.execCommand("copy");
      field.remove();
      if (!copied) throw new Error();
    }
    control.replaceChildren(icon("check"));
    window.setTimeout(() => control.replaceChildren(icon("copy")), 1200);
    toast(label + " copied");
  } catch {
    toast("Could not copy to the clipboard.");
  }
}

const readerDialog = $("message-dialog");
let readerRequest = 0;
async function openReader(message, account) {
  const request = ++readerRequest;
  $("reader-title").textContent = message.subject;
  $("reader-meta").replaceChildren(
    node("span", "", message.sender + (message.senderEmail && message.senderEmail !== message.sender ? " <" + message.senderEmail + ">" : "")),
    node("span", "", [account?.email, dateFormat.format(new Date(message.received))].filter(Boolean).join(" · "))
  );
  $("reader-verifications").replaceChildren(
    ...message.codes.map((value) => verification("code", value)),
    ...message.links.map((value) => verification("link", value))
  );
  $("reader-body").textContent = "Loading message…";
  readerDialog.showModal();
  try {
    const detail = await api("message/" + message.id);
    if (request !== readerRequest || !readerDialog.open) return;
    const parts = [detail.body || "This message has no displayable text."];
    if (detail.truncated) parts.push("The reader shows a limited portion of this message. Open Gmail for the full original.");
    $("reader-body").textContent = parts.join("\n\n");
  } catch (error) {
    if (request === readerRequest) $("reader-body").textContent = error.message;
  }
}

function closeReader() {
  ++readerRequest;
  readerDialog.close();
  for (const id of ["reader-title", "reader-meta", "reader-verifications", "reader-body"]) $(id).replaceChildren();
}

function isReaderBackdrop(event) {
  if (event.target !== readerDialog) return false;
  const bounds = readerDialog.getBoundingClientRect();
  return event.clientX < bounds.left || event.clientX > bounds.right ||
    event.clientY < bounds.top || event.clientY > bounds.bottom;
}

function showForm({ title, description, symbol, fields = [], actions = [], submit, wide = false }) {
  const dialog = $("form-dialog");
  $("form-icon").replaceChildren(icon(symbol));
  $("form-title").textContent = title;
  $("form-description").textContent = description;
  $("form-fields").replaceChildren(...fields);
  $("form-error").hidden = true;
  $("form-actions").replaceChildren(...actions);
  $("action-form").onsubmit = submit ? async (event) => {
    event.preventDefault();
    if ($("form-actions").querySelector('button[type="submit"]:disabled')) return;
    $("form-error").hidden = true;
    const submitButton = $("form-actions").querySelector('button[type="submit"]');
    if (submitButton) submitButton.disabled = true;
    try {
      await submit();
    } catch (error) {
      formError(error.message);
    } finally {
      if (submitButton) submitButton.disabled = false;
    }
  } : (event) => event.preventDefault();
  dialog.classList.toggle("import-dialog", wide);
  if (!dialog.open) dialog.showModal();
}

function formError(message) {
  $("form-error").textContent = message;
  $("form-error").hidden = false;
}

function submitButton(label) {
  const element = node("button", "button primary", label);
  element.type = "submit";
  return element;
}
function cancelButton() {
  return button("Cancel", "button secondary", () => $("form-dialog").close());
}

async function previewGmailFile(file, previousText, signal) {
  const maxBytes = 1024 * 1024;
  if (file.size > maxBytes) throw new Error("Choose a text file up to 1 MB.");
  let content;
  try {
    const bytes = new Uint8Array(await file.arrayBuffer());
    const encoding = bytes[0] === 255 && bytes[1] === 254 ? "utf-16le" :
      bytes[0] === 254 && bytes[1] === 255 ? "utf-16be" : "utf-8";
    try {
      content = new TextDecoder(encoding, { fatal: true }).decode(bytes);
    } catch {
      content = new TextDecoder("windows-1252").decode(bytes);
    }
    if (content.includes("\0")) throw new Error();
  } catch {
    throw new Error("That file could not be read as text. Choose a text file or paste the account text.");
  }
  const combined = [previousText.trim(), content.trim()].filter(Boolean).join("\n");
  if (new TextEncoder().encode(combined).length > maxBytes) throw new Error("Use up to 1 MB of account text per import.");
  return api("import_preview", { lines: combined }, signal);
}

function showImport(prefill = "") {
  const label = node("label", "", "Gmail accounts");
  const lines = node("textarea");
  lines.placeholder = "Email | App Password";
  lines.autocomplete = "off";
  lines.spellcheck = false;
  lines.required = true;
  lines.value = prefill;
  label.append(lines);

  const fileInput = node("input");
  fileInput.type = "file";
  fileInput.accept = "text/*,.txt,.csv,.tsv,.md,.log";
  fileInput.hidden = true;
  const status = node("p", "subtle import-count");
  status.setAttribute("role", "status");
  status.hidden = true;
  const chooseFile = button("Upload text file", "button secondary", null, "upload");
  const submit = submitButton("Import accounts");
  const tools = node("div", "import-tools");
  const appPasswords = node("a", "", "Create Gmail App Passwords");
  appPasswords.href = "https://myaccount.google.com/apppasswords";
  appPasswords.target = "_blank";
  appPasswords.rel = "noopener noreferrer";
  tools.append(appPasswords, fileInput, chooseFile);

  showForm({
    title: prefill ? "Update Gmail credentials" : "Add Gmail accounts",
    description: "Paste account text or upload a file. Maildesk finds the account entries automatically.",
    symbol: "plus", fields: [label, status, tools], actions: [cancelButton(), submit],
    wide: true, submit: async () => {
      const result = await api("import", { lines: lines.value });
      lines.value = "";
      $("form-dialog").close();
      await pull(true);
      toast(result.count + (result.count === 1 ? " account queued for sync" : " accounts queued for sync"));
    }
  });
  const resetPreview = attachImportPreview({
    lines, upload: fileInput, chooseFile, submit, status, error: $("form-error"), preview: previewGmailFile
  });
  $("form-dialog").addEventListener("close", resetPreview, { once: true });
  lines.focus();
}

function manageAccount(account) {
  const details = [];
  if (account.error) details.push(node("p", "form-error", account.error));
  if (account.lastSync) details.push(node("p", "detail", "Last synced " + dateFormat.format(new Date(account.lastSync))));
  showForm({
    title: "Manage Gmail account", description: account.email, symbol: "mail", fields: details,
    actions: [
      button("Remove", "button danger", () => confirmRemove(account)),
      button("Update credentials", "button secondary", () => showImport(account.email + "|")),
      button("Done", "button primary", () => $("form-dialog").close())
    ]
  });
}

function confirmRemove(account) {
  showForm({
    title: "Remove Gmail account?",
    description: account.email + " and its saved App Password will be removed from Maildesk.",
    symbol: "mail", actions: [cancelButton(), submitButton("Remove account")],
    submit: async () => {
      await api("remove", { accountId: account.id });
      $("form-dialog").close();
      await pull(true);
      toast("Account removed");
    }
  });
}

async function sync(accountId) {
  const key = accountId || "all";
  if (ui.pending.has(key)) return;
  ui.pending.add(key);
  render();
  try {
    await api("sync", { accountId: accountId || null });
    await pull(true);
  } catch (error) {
    toast(error.message);
  } finally {
    ui.pending.delete(key);
    render();
  }
}

document.querySelectorAll("[data-icon]").forEach((element) => { element.innerHTML = svg(element.dataset.icon); });
document.querySelectorAll("[data-filter]").forEach((element) => {
  element.addEventListener("click", () => selectView(element.dataset.filter, element.dataset.filter === "all" ? null : ui.account));
});
document.querySelectorAll("[data-action=add]").forEach((element) => element.addEventListener("click", () => showImport()));
$("sync-button").addEventListener("click", () => sync());
document.querySelectorAll("[data-close]").forEach((element) => {
  element.addEventListener("click", () => {
    if (element.dataset.close === "message-dialog") closeReader();
    else $(element.dataset.close).close();
  });
});
$("form-dialog").addEventListener("close", () => {
  if ($("form-dialog").open) return;
  $("form-fields").replaceChildren();
  $("action-form").onsubmit = null;
});
readerDialog.addEventListener("cancel", (event) => {
  event.preventDefault();
  closeReader();
});
let pressedBackdrop = false;
readerDialog.addEventListener("pointerdown", (event) => {
  pressedBackdrop = event.button === 0 && isReaderBackdrop(event);
});
readerDialog.addEventListener("click", (event) => {
  if (pressedBackdrop && isReaderBackdrop(event)) closeReader();
  pressedBackdrop = false;
});
$("search").addEventListener("input", (event) => {
  ui.query = event.target.value.trim().toLowerCase();
  ui.limit = 25;
  const { accounts, messages } = displayed();
  renderFeed(ui.account ? messages.filter((message) => message.accountId === ui.account) : messages, accounts);
});
$("more-button").addEventListener("click", () => {
  ui.limit += 25;
  render();
});
pull().catch((error) => { $("sync-status").textContent = error.message; });
window.setInterval(() => {
  if (document.visibilityState === "visible") pull().catch((error) => { $("sync-status").textContent = error.message; });
}, 3000);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") pull(true).catch((error) => { $("sync-status").textContent = error.message; });
});
