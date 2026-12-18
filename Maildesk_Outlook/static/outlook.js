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
  lock: '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3m-4 4v3"/>',
  x: '<path d="m6 6 12 12M18 6 6 18"/>',
  copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 4H6a2 2 0 0 0-2 2v10"/>',
  external: '<path d="M13 4h7v7m0-7-9 9"/><path d="M17 13v6a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V8a1 1 0 0 1 1-1h6"/>',
  more: '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3m0 14v3M2 12h3m14 0h3M5 5l2 2m10 10 2 2M5 19l2-2M17 7l2-2"/><circle cx="12" cy="12" r="7"/>',
  upload: '<path d="M12 15V4m-4 4 4-4 4 4M4 15v4h16v-4"/>'
};

const $ = (id) => document.getElementById(id);
const numberFormat = new Intl.NumberFormat();
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const initial = new URLSearchParams(location.search);
const ui = {
  data: null, account: Number(initial.get("account")) || null, filter: "all",
  query: "", page: 1, limit: 25, syncing: new Set(), toastTimer: null
};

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
    if (control.classList.contains("icon-button")) {
      control.replaceChildren(icon("check"));
      window.setTimeout(() => control.replaceChildren(icon("copy")), 1200);
    }
    toast(label + " copied");
  } catch {
    toast("Could not copy to the clipboard.");
  }
}

const readerDialog = $("message-dialog");
let readerRequest = 0;
async function openReader(message) {
  const request = ++readerRequest;
  $("reader-title").textContent = message.subject;
  $("reader-meta").replaceChildren(
    node("span", "", message.sender + (message.senderEmail && message.senderEmail !== message.sender ? " <" + message.senderEmail + ">" : "")),
    node("span", "", [message.accountEmail, dateLabel(message.received)].filter(Boolean).join(" · "))
  );
  $("reader-verifications").replaceChildren(
    ...message.codes.map((value) => verification("code", value)),
    ...message.links.map((value) => verification("link", value))
  );
  $("reader-body").textContent = "Loading message…";
  readerDialog.showModal();
  try {
    const detail = await api("message_body/" + message.accountId + "/" + encodeURIComponent(message.messageId));
    if (request !== readerRequest || !readerDialog.open) return;
    $("reader-verifications").replaceChildren(
      ...(detail.codes || message.codes).map((value) => verification("code", value)),
      ...(detail.links || message.links).map((value) => verification("link", value))
    );
    $("reader-body").textContent = detail.content || "This message has no displayable text.";
    pull().catch(() => {});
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

function dateLabel(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : dateFormat.format(date);
}

async function api(path, options = {}) {
  const response = await (window.maildeskFetch || fetch)("/api/" + path, {
    cache: "no-store", ...options, headers: { "X-Requested-With": "XMLHttpRequest", ...options.headers }
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || "Could not load Outlook mail.");
  return payload;
}

let stateRequest = 0;
let accountSignature = "";
async function pull(force = false) {
  const request = ++stateRequest;
  const filters = new URLSearchParams({ page: ui.page });
  if (ui.account) filters.set("account", ui.account);
  const data = await api("dashboard?" + filters);
  if (request !== stateRequest) return;
  const changed = force || JSON.stringify(data) !== JSON.stringify(ui.data);
  ui.data = data;
  ui.page = data.page;
  if (ui.account && !data.selection) {
    ui.account = null;
    const url = new URL(location.href);
    url.searchParams.delete("account");
    history.replaceState(null, "", url);
  }
  if (changed) render();
}

function load() {
  pull(true).catch((error) => toast(error.message));
}

function chooseAccount(id) {
  ui.account = id === ui.account ? null : id;
  ui.limit = 25;
  const url = new URL(location.href);
  if (ui.account) url.searchParams.set("account", ui.account);
  else url.searchParams.delete("account");
  history.replaceState(null, "", url);
  load();
}

const accountRemoval = $("dashboard") ? new AccountRemoval(
  (ids) => api("remove_accounts", {
    method: "POST",
    body: JSON.stringify({ accountIds: ids }),
    headers: { "Content-Type": "application/json" }
  }),
  (count) => {
    toast("Removed " + count + (count === 1 ? " account" : " accounts"));
    load();
  }
) : null;

function renderAccounts(accounts, paged) {
  const signature = JSON.stringify([accounts, paged, ui.account, [...ui.syncing]]);
  if (signature === accountSignature) return;
  accountSignature = signature;
  const list = $("account-list");
  const focusId = document.activeElement?.dataset.focus;
  accountRemoval.beginRows(accounts, paged);
  list.replaceChildren();
  if (!accounts.length) {
    list.append(node("p", "account-empty", "No accounts connected"));
  }
  accounts.forEach((account, index) => {
    const row = node("div", "account");
    const select = button("", "account-select", () => chooseAccount(account.id));
    select.title = account.email;
    select.dataset.focus = "select-" + account.id;
    select.setAttribute("aria-pressed", String(ui.account === account.id));
    select.append(avatar(account.email.split("@")[0], index));
    const caption = node("span", "account-copy");
    const busy = account.syncing || ui.syncing.has(account.id);
    const error = account.status?.includes("error");
    const status = node("small");
    status.append(node("i", "dot " + (error ? "error" : account.status === "ok" ? "ok" : "")),
      document.createTextNode(busy ? "Syncing…" : !account.enabled ? "Paused" : error ? "Sync error" :
        account.status === "ok" ? numberFormat.format(account.messageCount) + (account.messageCount === 1 ? " message" : " messages") : "Waiting to sync"));
    if (account.error_msg) status.title = account.error_msg;
    caption.append(node("strong", "", account.email), status);
    select.append(caption);
    const refresh = button("Refresh " + account.email, "icon-button account-refresh" + (busy ? " spinning" : ""),
      () => refreshAccount(account.id), "refresh");
    refresh.disabled = busy;
    refresh.dataset.focus = "refresh-" + account.id;
    const copy = button("Copy email address " + account.email, "icon-button account-copy-address",
      (event) => copyText(account.email, event.currentTarget, "Email address"), "copy");
    copy.dataset.focus = "copy-" + account.id;
    const manage = button("Manage " + account.email, "icon-button account-manage", () => manageAccount(account), "more");
    manage.dataset.focus = "manage-" + account.id;
    row.append(accountRemoval.checkbox(account), select, copy, refresh, manage);
    list.append(row);
  });
  accountRemoval.update();
  if (focusId) {
    const next = [...list.querySelectorAll("[data-focus]")].find((element) => element.dataset.focus === focusId);
    if (next && !next.disabled) next.focus({ preventScroll: true });
  }
}

function render() {
  const { accounts, messages, stats, selection, page, pages, polling, progress } = ui.data;
  const codes = messages.filter((message) => message.codes.length).length;
  const links = messages.filter((message) => message.links.length).length;
  const titles = { all: "Unified inbox", codes: "Verification codes", links: "Verification links" };
  $("mode-dot").className = "dot " + (stats.errors ? "error" : stats.connected ? "ok" : "");
  $("mode-label").textContent = polling ? "Checking Outlook inboxes" : stats.errors ?
    numberFormat.format(stats.errors) + (stats.errors === 1 ? " account needs attention" : " accounts need attention") : "Local Outlook reader";
  $("page-title").textContent = titles[ui.filter];
  $("page-description").textContent = selection?.email || "Read Outlook and Hotmail messages from one place.";
  $("poll-progress").textContent = polling ? progress : "";
  $("poll-tools").hidden = !polling && !stats.errors;
  $("sync-all").disabled = polling || !stats.total;
  $("retry-errors").hidden = !stats.errors || polling;
  $("error-count").textContent = numberFormat.format(stats.errors);
  $("stat-total").textContent = numberFormat.format(stats.total);
  $("stat-connected").textContent = numberFormat.format(stats.connected);
  $("stat-messages").textContent = numberFormat.format(messages.length);
  $("stat-verifications").textContent = numberFormat.format(messages.reduce((n, message) => n + message.codes.length + message.links.length, 0));
  $("nav-all").textContent = numberFormat.format(messages.length);
  $("nav-codes").textContent = numberFormat.format(codes);
  $("nav-links").textContent = numberFormat.format(links);
  $("account-paging").hidden = pages <= 1;
  $("prev-page").disabled = page <= 1;
  $("next-page").disabled = page >= pages;
  $("account-page").textContent = numberFormat.format(page) + " / " + numberFormat.format(pages);
  document.querySelectorAll("[data-filter]").forEach((control) => {
    if (control.dataset.filter === ui.filter) control.setAttribute("aria-current", "page");
    else control.removeAttribute("aria-current");
  });
  renderAccounts(accounts, pages > 1);
  renderFeed();
}

function messageRow(message) {
  const row = node("article", "message");
  const open = button("", "message-line", () => openReader(message));
  open.setAttribute("aria-label", "Read " + message.subject);
  const text = node("span", "message-text");
  const meta = node("span", "message-meta");
  meta.append(node("span", "sender", message.sender), node("span", "account-tag", message.accountEmail));
  const subject = node("strong", "subject", message.subject);
  subject.title = message.subject;
  text.append(meta, subject, node("span", "preview", message.preview || "Open to view the message"));
  open.append(avatar(message.sender, message.accountId), text);
  row.append(open);
  const items = node("div", "verifications");
  if (message.codes.length && ui.filter !== "links") items.append(verification("code", message.codes[0]));
  if (message.links.length && ui.filter !== "codes") items.append(verification("link", message.links[0]));
  if (items.childElementCount) row.append(items);
  if (dateLabel(message.received)) {
    const time = node("time", "", relativeTime(message.received));
    time.dateTime = message.received;
    time.title = dateLabel(message.received);
    row.append(time);
  }
  return row;
}

function renderFeed() {
  if (!ui.data) return;
  const messages = ui.data.messages.filter((message) => {
    if (ui.filter === "codes" && !message.codes.length) return false;
    if (ui.filter === "links" && !message.links.length) return false;
    return !ui.query || [message.sender, message.senderEmail, message.accountEmail, message.subject,
      message.preview, ...message.codes, ...message.links].some((value) => value.toLowerCase().includes(ui.query));
  });
  $("feed-title").textContent = ui.filter === "all" ? "Recent messages" : ui.filter === "codes" ? "Messages with codes" : "Messages with links";
  $("message-count").textContent = numberFormat.format(messages.length);
  $("feed-footer").hidden = messages.length <= ui.limit;
  const list = $("messages");
  list.replaceChildren(...messages.slice(0, ui.limit).map(messageRow));
  if (!messages.length) {
    const empty = node("div", "empty");
    const hasAccounts = Boolean(ui.data.stats.total);
    empty.append(icon("inbox"), node("h3", "", hasAccounts ? "No messages in this view" : "Connect your first Outlook account"),
      node("p", "", hasAccounts ? "Sync your inboxes or adjust your search and filters." : "Import your accounts to start reading mail."));
    if (!hasAccounts) {
      empty.append(button("Add accounts", "button primary", () => openAccountImport(), "plus"));
    }
    list.append(empty);
  }
}

async function refreshAccount(id) {
  if (ui.syncing.has(id)) return;
  ui.syncing.add(id);
  render();
  try {
    const response = await (window.maildeskFetch || fetch)("/force_check/" + id, {
      method: "POST", headers: { "X-Requested-With": "XMLHttpRequest" }
    });
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.error || "Account sync failed.");
    toast(data.status === "ok" ? "Synced " + data.email : "Account sync is in progress");
  } catch (error) {
    toast(error.message);
  } finally {
    ui.syncing.delete(id);
    render();
    load();
  }
}

function manageAccount(account, confirm = false) {
  const dialog = $("manage-dialog");
  $("manage-title").textContent = confirm ? "Remove Outlook account?" : "Manage Outlook account";
  $("manage-description").textContent = confirm ? account.email + " will be removed from this reader." : account.email;
  const details = $("manage-details");
  details.replaceChildren();
  if (!confirm && account.last_check) {
    details.append(node("p", "detail", "Last synced " + dateLabel(account.last_check)));
  }
  if (!confirm && account.error_msg) {
    details.append(node("p", "form-error", account.error_msg));
  }
  const error = $("manage-error");
  error.hidden = true;
  const actions = $("manage-actions");
  if (confirm) {
    actions.replaceChildren(
      button("Cancel", "button secondary", () => manageAccount(account)),
      button("Remove account", "button danger", async (event) => {
        const control = event.currentTarget;
        control.disabled = true;
        try {
          const response = await (window.maildeskFetch || fetch)("/delete/" + account.id, {
            method: "POST", headers: { "X-Requested-With": "XMLHttpRequest" }
          });
          const result = await response.json();
          if (!response.ok || !result.ok) throw new Error(result.error || "Could not remove the account.");
          dialog.close();
          if (ui.account === account.id) chooseAccount(account.id);
          else load();
          toast("Account removed");
        } catch (failure) {
          error.textContent = failure.message;
          error.hidden = false;
          control.disabled = false;
        }
      })
    );
  } else {
    actions.replaceChildren(
      button("Remove", "button danger", () => manageAccount(account, true)),
      button("Update credentials", "button secondary", () => {
        dialog.close();
        openAccountImport(account);
      }),
      button("Done", "button primary", () => dialog.close())
    );
  }
  if (!dialog.open) dialog.showModal();
}

function openAccountImport(account = null, exportOnly = false) {
  const dialog = $("import-dialog");
  const form = $("account-import");
  form.reset();
  form.elements.account_id.value = account?.id || "";
  form.elements.accounts_text.value = account ? account.email + "|" : "";
  $("import-title").textContent = account ? "Update Outlook credentials" : "Add Outlook accounts";
  $("import-description").textContent = account ? "Paste the updated account line for " + account.email + "." :
    "Paste account text or upload a file. Maildesk finds the account entries automatically.";
  form.querySelector('[type="submit"]').hidden = exportOnly;
  if (exportOnly) {
    $("import-title").textContent = "Export email|pass";
    $("import-description").textContent = "Paste your original Outlook account list or upload the text file.";
  }
  if (!dialog.open) dialog.showModal();
  const input = form.elements.accounts_text;
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
}

function setupAccountImport() {
  const dialog = $("import-dialog");
  const form = $("account-import");
  const lines = form.elements.accounts_text;
  const upload = form.elements.accounts_file;
  const submit = form.querySelector('[type="submit"]');
  const exportButton = $("export-import-email-pass");
  const error = $("import-error");

  document.querySelectorAll("[data-open-import]").forEach((control) => {
    control.addEventListener("click", () => openAccountImport());
  });
  dialog.querySelectorAll("[data-close-import]").forEach((control) => {
    control.addEventListener("click", () => dialog.close());
  });
  const resetPreview = attachImportPreview({
    lines, upload, chooseFile: $("import-file-button"), submit, status: $("import-count"), error,
    preview: (file, previousText, signal) => {
      const body = accountImportData(form, previousText);
      body.set("accounts_file", file);
      return sendOutlookImport("/api/import_preview", body, signal);
    }
  });
  dialog.addEventListener("close", () => {
    resetPreview();
    form.reset();
    error.hidden = true;
  });
  exportButton.addEventListener("click", async () => {
    if (submit.disabled) return;
    exportButton.disabled = true;
    error.hidden = true;
    try {
      await downloadOutlookExport(form.dataset.exportUrl, "accounts_email_pass.txt", {
        method: "POST", body: accountImportData(form, lines.value), headers: { "X-Requested-With": "XMLHttpRequest" }
      });
    } catch (failure) {
      if (dialog.open) {
        error.textContent = failure.message;
        error.hidden = false;
      }
    } finally {
      exportButton.disabled = false;
    }
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submit.disabled || submit.hidden || exportButton.disabled) return;
    submit.disabled = true;
    error.hidden = true;
    try {
      const result = await sendOutlookImport(form.action, accountImportData(form, lines.value));
      const updating = Boolean(form.elements.account_id.value);
      dialog.close();
      toast(updating ? "Account credentials updated" :
        "Imported " + numberFormat.format(result.count) + (result.count === 1 ? " account" : " accounts"));
      load();
    } catch (failure) {
      error.textContent = failure.message;
      error.hidden = false;
    } finally {
      submit.disabled = false;
    }
  });
  const exportOnly = initial.get("export_email_pass") === "1";
  if (exportOnly || initial.get("add") === "1") {
    const url = new URL(location.href);
    url.searchParams.delete("add");
    url.searchParams.delete("export_email_pass");
    history.replaceState(null, "", url);
    openAccountImport(null, exportOnly);
  }
}

function accountImportData(form, lines) {
  const body = new FormData(form);
  body.delete("accounts_file");
  // Keep long text previews within the same limit as uploaded files.
  body.set("accounts_text", new Blob([lines], { type: "text/plain" }), "accounts.txt");
  return body;
}

async function sendOutlookImport(url, body, signal) {
  const response = await (window.maildeskFetch || fetch)(url, {
    method: "POST", body, signal, headers: { "X-Requested-With": "XMLHttpRequest" }
  });
  const result = await response.json().catch(() => null);
  if (!response.ok || !result) {
    throw new Error(result?.error || (response.status === 413 ? "The import is too large." : "Could not read the Outlook account entries."));
  }
  return result;
}

async function downloadOutlookExport(target, filename, options) {
  const response = await (window.maildeskFetch || fetch)(target, options);
  if (!response.ok) {
    const result = await response.json().catch(() => null);
    throw new Error(result?.error || "Could not export Outlook accounts.");
  }
  const url = URL.createObjectURL(await response.blob());
  const file = node("a");
  file.href = url;
  file.download = filename;
  file.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

document.querySelectorAll("[data-icon]").forEach((element) => { element.innerHTML = svg(element.dataset.icon); });
document.querySelectorAll("[data-confirm]").forEach((form) => {
  form.addEventListener("submit", (event) => {
    if (!window.confirm(form.dataset.confirm)) event.preventDefault();
  });
});
document.querySelectorAll("[data-copy]").forEach((control) => {
  control.addEventListener("click", () => copyText(control.dataset.copy, control, control.dataset.copyLabel || "Value"));
});

if (window.maildeskFetch) {
  const settings = $("outlook-settings");
  const headers = { "X-Requested-With": "XMLHttpRequest" };
  const setSettings = (values) => {
    settings.elements.max_workers.value = values.max_workers;
    settings.elements.poll_interval.value = values.poll_interval;
  };
  if (settings) {
    window.maildeskFetch(location.pathname, { headers }).then((response) => {
      if (!response.ok) throw new Error("Could not load Outlook settings.");
      return response.json();
    }).then(setSettings).catch((error) => toast(error.message));
    document.querySelectorAll("[data-outlook-download]").forEach((link) => link.addEventListener("click", async (event) => {
      event.preventDefault();
      try {
        await downloadOutlookExport(link.href, link.dataset.outlookDownload);
      } catch (error) {
        toast(error.message);
      }
    }));
  }

  const actions = [settings, $("sync-all")?.form, $("retry-errors"), document.querySelector("form[data-confirm]")];
  actions.filter(Boolean).forEach((form) => form.addEventListener("submit", async (event) => {
    if (event.defaultPrevented) return;
    event.preventDefault();
    const submit = event.submitter;
    if (submit) submit.disabled = true;
    try {
      const response = await window.maildeskFetch(form.action, { method: "POST", headers, body: new FormData(form) });
      if (!response.ok) throw new Error("Could not complete the Outlook action.");
      if (settings) {
        setSettings(await response.json());
        toast(form === settings ? "Settings saved." : "Local Outlook data cleared.");
      } else {
        toast("Sync queued.");
        load();
      }
    } catch (error) {
      toast(error.message);
    } finally {
      if (submit) submit.disabled = false;
    }
  }));
}

if ($("dashboard")) {
  setupAccountImport();
  document.querySelectorAll("[data-filter]").forEach((control) => {
    control.addEventListener("click", () => {
      ui.filter = control.dataset.filter;
      ui.limit = 25;
      if (ui.filter === "all" && ui.account) chooseAccount(ui.account);
      else if (ui.data) render();
    });
  });
  $("prev-page").addEventListener("click", () => { ui.page -= 1; load(); });
  $("next-page").addEventListener("click", () => { ui.page += 1; load(); });
  document.querySelector("[data-close-manage]").addEventListener("click", () => $("manage-dialog").close());
  $("search").addEventListener("input", (event) => {
    ui.query = event.target.value.trim().toLowerCase();
    ui.limit = 25;
    renderFeed();
  });
  $("more-button").addEventListener("click", () => { ui.limit += 25; renderFeed(); });
  document.querySelector("[data-close-reader]").addEventListener("click", closeReader);
  readerDialog.addEventListener("cancel", (event) => { event.preventDefault(); closeReader(); });
  let pressedBackdrop = false;
  readerDialog.addEventListener("pointerdown", (event) => {
    pressedBackdrop = event.button === 0 && isReaderBackdrop(event);
  });
  readerDialog.addEventListener("click", (event) => {
    if (pressedBackdrop && isReaderBackdrop(event)) closeReader();
    pressedBackdrop = false;
  });
  load();
  window.setInterval(() => {
    if (document.visibilityState === "visible") pull().catch(() => {});
  }, 5000);
}
