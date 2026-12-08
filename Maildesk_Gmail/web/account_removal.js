"use strict";

class AccountRemoval {
  constructor(remove, onRemoved) {
    this.remove = remove;
    this.onRemoved = onRemoved;
    this.selected = new Set();
    this.visible = new Map();

    this.toolbar = document.getElementById("account-selection");
    this.selectAll = document.getElementById("account-select-all");
    this.selectLabel = document.getElementById("account-select-label");
    this.removeButton = document.getElementById("remove-selected");
    this.dialog = document.getElementById("bulk-remove-dialog");
    this.description = document.getElementById("bulk-remove-description");
    this.error = document.getElementById("bulk-remove-error");
    this.cancel = document.getElementById("bulk-remove-cancel");
    this.confirm = document.getElementById("bulk-remove-confirm");

    this.selectAll.addEventListener("change", () => {
      for (const [id, checkbox] of this.visible) {
        if (this.selectAll.checked) this.selected.add(id);
        else this.selected.delete(id);
        checkbox.checked = this.selectAll.checked;
      }
      this.update();
    });
    this.removeButton.addEventListener("click", () => {
      const count = this.selected.size;
      if (!count) return;
      this.description.textContent = "Remove " + count + (count === 1 ? " selected account" : " selected accounts") + " from this reader?";
      this.error.hidden = true;
      this.dialog.showModal();
    });
    this.cancel.addEventListener("click", () => this.dialog.close());
    this.dialog.addEventListener("cancel", (event) => {
      if (this.confirm.disabled) event.preventDefault();
    });
    this.confirm.addEventListener("click", () => this.removeSelected());
  }

  beginRows(accounts, paged = false) {
    this.visible.clear();
    this.selectLabel.textContent = paged ? "Select page" : "Select all";
    if (!paged) {
      const existing = new Set(accounts.map((account) => account.id));
      for (const id of this.selected) {
        if (!existing.has(id)) this.selected.delete(id);
      }
    }
  }

  checkbox(account) {
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.className = "account-checkbox";
    checkbox.checked = this.selected.has(account.id);
    checkbox.dataset.focus = "check-" + account.id;
    checkbox.setAttribute("aria-label", "Select " + account.email);
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) this.selected.add(account.id);
      else this.selected.delete(account.id);
      this.update();
    });
    this.visible.set(account.id, checkbox);
    return checkbox;
  }

  update() {
    const count = [...this.visible.keys()].filter((id) => this.selected.has(id)).length;
    this.toolbar.hidden = !this.visible.size && !this.selected.size;
    this.selectAll.disabled = !this.visible.size;
    this.selectAll.checked = Boolean(this.visible.size) && count === this.visible.size;
    this.selectAll.indeterminate = count > 0 && count < this.visible.size;
    this.removeButton.hidden = !this.selected.size;
    this.removeButton.textContent = "Remove selected (" + this.selected.size + ")";
  }

  async removeSelected() {
    if (this.confirm.disabled) return;
    const ids = [...this.selected];
    this.confirm.disabled = true;
    this.cancel.disabled = true;
    this.error.hidden = true;
    try {
      const result = await this.remove(ids);
      for (const id of ids) {
        this.selected.delete(id);
        if (this.visible.has(id)) this.visible.get(id).checked = false;
      }
      this.update();
      this.dialog.close();
      this.onRemoved(result.removed);
    } catch (failure) {
      this.error.textContent = failure.message;
      this.error.hidden = false;
    } finally {
      this.cancel.disabled = false;
      this.confirm.disabled = false;
    }
  }
}

function positionReaderSections() {
  const content = document.querySelector(".main-content");
  const footer = document.querySelector(".sidebar > .sidebar-footer");
  if (!content || !footer) return;

  const sidebar = footer.parentElement;
  const accounts = sidebar.querySelector(".accounts");
  const metrics = content.querySelector(".metrics");
  const mobile = window.matchMedia("(max-width: 640px)");
  const update = () => {
    if (mobile.matches === (footer.parentElement === content)) return;

    const focused = document.activeElement;
    if (mobile.matches) {
      if (accounts && metrics) metrics.after(accounts);
      content.append(footer);
    } else {
      sidebar.append(footer);
      if (accounts) sidebar.insertBefore(accounts, footer);
    }
    if (footer.contains(focused) || accounts?.contains(focused)) {
      focused.focus({ preventScroll: true });
    }
  };

  mobile.addEventListener("change", update);
  update();
}

positionReaderSections();
