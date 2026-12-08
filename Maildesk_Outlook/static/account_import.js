"use strict";

function attachImportPreview({ lines, upload, chooseFile, submit, status, error, preview }) {
  let pending = null;

  function unlock() {
    pending = null;
    lines.readOnly = false;
    chooseFile.disabled = false;
    submit.disabled = false;
  }

  chooseFile.addEventListener("click", () => upload.click());
  lines.addEventListener("input", () => { status.hidden = true; });
  upload.addEventListener("change", async () => {
    const file = upload.files[0];
    upload.value = "";
    if (!file || submit.disabled) return;

    const request = new AbortController();
    pending = request;
    error.hidden = true;
    status.textContent = "Reading account entries…";
    status.hidden = false;
    lines.readOnly = true;
    chooseFile.disabled = true;
    submit.disabled = true;
    try {
      const result = await preview(file, lines.value, request.signal);
      if (pending !== request) return;
      lines.value = result.lines;
      lines.setSelectionRange(0, 0);
      lines.scrollTop = 0;
      status.textContent = result.count.toLocaleString() + (result.count === 1 ? " account found" : " accounts found");
    } catch (failure) {
      if (pending !== request) return;
      status.hidden = true;
      error.textContent = failure.message;
      error.hidden = false;
    } finally {
      if (pending === request) unlock();
    }
  });

  return () => {
    if (pending) {
      pending.abort();
      unlock();
    }
    status.hidden = true;
  };
}
