"use strict";

const settings = document.getElementById("settings-form");
const interval = settings.elements.syncMinutes;
const save = settings.querySelector('button[type="submit"]');
const exportButton = document.getElementById("export-button");
const status = document.getElementById("settings-status");

async function request(path, payload) {
  const headers = { "X-Maildesk": "1" };
  const options = { headers, cache: "no-store" };
  if (payload !== undefined) {
    headers["Content-Type"] = "application/json";
    options.method = "POST";
    options.body = JSON.stringify(payload);
  }
  const response = await (window.maildeskFetch || fetch)("./api/" + path, options);
  if (!response.ok) {
    const detail = await response.json().catch(() => null);
    throw new Error(detail?.error || "Maildesk could not complete the request.");
  }
  return response;
}

settings.addEventListener("submit", async (event) => {
  event.preventDefault();
  save.disabled = true;
  try {
    await request("settings", { syncMinutes: interval.valueAsNumber });
    status.textContent = "Settings saved.";
  } catch (error) {
    status.textContent = error.message;
  } finally {
    save.disabled = false;
  }
});

exportButton.addEventListener("click", async () => {
  exportButton.disabled = true;
  try {
    const response = await request("export");
    const file = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = file;
    link.download = "gmail_accounts.txt";
    document.body.append(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(file), 1000);
  } catch (error) {
    status.textContent = error.message;
  } finally {
    exportButton.disabled = false;
  }
});

request("settings").then((response) => response.json()).then((saved) => {
  interval.value = saved.syncMinutes;
  save.disabled = false;
}).catch((error) => { status.textContent = error.message; });
