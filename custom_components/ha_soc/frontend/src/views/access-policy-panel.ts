import { LitElement, css, html, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import { sharedStyles } from "../styles";
import type { HomeAssistant } from "../types";
import {
  AccessPolicyAction,
  AccessPolicyState,
  KioskAccountCandidate,
  KioskDeviceCandidate,
  applyAccessPolicy,
  fetchAccessPolicy,
  fetchKioskCandidates,
  issueKioskPassword,
  removeKiosk,
  saveAccessPolicy,
  setKiosk,
} from "../data/ha-soc-ws";

const NEW_ACCOUNT = "__new__";

const PROVIDER_STATUS: Record<string, string> = {
  pending_apply: "Apply the changes to update the sign-in file.",
  not_included:
    "The sign-in file is ready, but configuration.yaml does not include it. Add these lines, merging them into an existing homeassistant: section, then check the configuration and restart Home Assistant.",
  restart_required: "Restart Home Assistant to use the updated sign-in file.",
  active: "Home Assistant is using the sign-in file.",
};

const FIELD_LABELS: Record<string, string> = {
  active: "Active",
  group: "Group",
  local_only: "Local only",
};

const show = (value: string | boolean) => (value === true ? "yes" : value === false ? "no" : value);

/** Assigns kiosks to devices and accounts, then reviews and applies ha_soc/access.yaml. Fires "access-policy-applied" after a change. */
@customElement("ha-soc-access-policy")
export class HaSocAccessPolicy extends LitElement {
  static styles = [
    sharedStyles,
    css`
      :host {
        padding: 0;
        max-width: none;
        margin: 0;
      }
      textarea,
      pre {
        box-sizing: border-box;
        width: 100%;
        font-family: ui-monospace, Menlo, Consolas, monospace;
        font-size: 12.5px;
        line-height: 1.5;
        color: inherit;
        background: transparent;
        border: 1px solid var(--divider-color, #444);
        border-radius: 6px;
        padding: 8px;
      }
      textarea {
        min-height: 260px;
        resize: vertical;
        white-space: pre;
        overflow-x: auto;
      }
      pre {
        overflow-x: auto;
        user-select: all;
      }
      .problem {
        color: var(--error-color, #db4437);
      }
      .assign {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
        gap: 12px;
        align-items: end;
        margin: 8px 0;
      }
      .assign label {
        display: flex;
        flex-direction: column;
        gap: 4px;
        font-size: 12.5px;
        font-weight: 600;
      }
      .assign select,
      .assign input {
        box-sizing: border-box;
        width: 100%;
        font: inherit;
        font-weight: 400;
        color: inherit;
        background: transparent;
        border: 1px solid var(--divider-color, #444);
        border-radius: 6px;
        padding: 7px 8px;
      }
      details {
        margin-top: 16px;
      }
      summary {
        cursor: pointer;
        font-weight: 600;
        font-size: 13px;
        margin-bottom: 8px;
      }
    `,
  ];

  @property({ attribute: false }) hass!: HomeAssistant;

  @state() private _data: AccessPolicyState | null = null;
  @state() private _draft = "";
  @state() private _busy = false;
  @state() private _error: string | null = null;
  // Shown once and never fetched again; cleared by Done or any other action.
  @state() private _issued: { kiosk: string; username: string; password: string } | null = null;
  @state() private _devices: KioskDeviceCandidate[] = [];
  @state() private _accounts: KioskAccountCandidate[] = [];
  @state() private _signIn: "trusted_address" | "password" = "trusted_address";
  @state() private _deviceId = "";
  @state() private _accountId = "";
  @state() private _newAccount = "";
  @state() private _kioskName = "";

  connectedCallback(): void {
    super.connectedCallback();
    void this._run(() => fetchAccessPolicy(this.hass));
  }

  private async _loadCandidates() {
    try {
      const found = await fetchKioskCandidates(this.hass);
      this._devices = found.devices;
      this._accounts = found.accounts;
    } catch {
      // The form then offers no devices; the file editor still works.
      this._devices = [];
      this._accounts = [];
    }
  }

  private get _device(): KioskDeviceCandidate | undefined {
    return this._devices.find((device) => device.id === this._deviceId);
  }

  private _onDevice(e: Event) {
    this._deviceId = (e.target as HTMLSelectElement).value;
    if (!this._kioskName.trim() && this._device) this._kioskName = this._device.name.slice(0, 64);
  }

  private get _kioskUser(): string {
    if (this._accountId === NEW_ACCOUNT) return this._newAccount.trim();
    const account = this._accounts.find((item) => item.id === this._accountId);
    if (!account) return "";
    // The file refers to an account by name unless two accounts share it.
    return this._accounts.filter((item) => item.name === account.name).length > 1 ? account.id : account.name;
  }

  private get _canAdd(): boolean {
    return (
      !!this._kioskName.trim() &&
      !!this._kioskUser &&
      (this._signIn === "password" || !!this._device) &&
      !this._dirty
    );
  }

  private async _onAdd() {
    const d = this._data;
    if (!d || !this._canAdd) return;
    const kiosk = {
      name: this._kioskName.trim(),
      user: this._kioskUser,
      sign_in: this._signIn,
      address: this._signIn === "trusted_address" ? this._device!.address : null,
    };
    if (
      d.kiosks.some((item) => item.name === kiosk.name) &&
      !confirm(`Replace the kiosk named ${kiosk.name}?`)
    )
      return;
    if (await this._run(() => setKiosk(this.hass, kiosk, d.sha256))) {
      this._deviceId = "";
      this._accountId = "";
      this._newAccount = "";
      this._kioskName = "";
    }
  }

  private async _onRemove(name: string) {
    const d = this._data;
    if (!d || !confirm(`Remove ${name} from the kiosk list? Its account is kept.`)) return;
    await this._run(() => removeKiosk(this.hass, name, d.sha256));
  }

  private get _dirty(): boolean {
    return !!this._data && this._draft !== (this._data.content ?? this._data.template);
  }

  private async _run(action: () => Promise<AccessPolicyState>): Promise<boolean> {
    this._busy = true;
    this._error = null;
    this._issued = null;
    try {
      this._data = await action();
      this._draft = this._data.content ?? this._data.template;
      await this._loadCandidates();
      return true;
    } catch (err: any) {
      this._error = err?.message ?? String(err);
      return false;
    } finally {
      this._busy = false;
    }
  }

  private _onReload() {
    if (this._dirty && !confirm("Discard your unsaved changes and load the file from disk?")) return;
    void this._run(() => fetchAccessPolicy(this.hass));
  }

  private async _onApply() {
    const reviewId = this._data?.review_id;
    if (!reviewId || !confirm("Apply the changes listed here?")) return;
    await this._run(() => applyAccessPolicy(this.hass, reviewId));
    this.dispatchEvent(new CustomEvent("access-policy-applied"));
    if (!this._error) return;
    // A refused or partly finished apply leaves the listed changes out of date.
    const message = this._error;
    await this._run(() => fetchAccessPolicy(this.hass));
    this._error = message;
  }

  private async _onIssue(kiosk: string, replaces: boolean) {
    if (replaces && !confirm(`Replace the password for ${kiosk}? The kiosk is signed out until you enter the new one.`))
      return;
    this._busy = true;
    this._error = null;
    this._issued = null;
    try {
      const issued = await issueKioskPassword(this.hass, kiosk);
      this._data = await fetchAccessPolicy(this.hass);
      this._issued = { kiosk, ...issued };
    } catch (err: any) {
      this._error = err?.message ?? String(err);
    } finally {
      this._busy = false;
    }
  }

  private _describe(action: AccessPolicyAction) {
    if (action.action === "create_user")
      return html`Create the local-only account <strong>${action.user}</strong> (group: ${action.group})`;
    if (action.action === "write_auth_providers")
      return html`Update <code>${action.path}</code>. Signs in without a password:
        ${action.addresses?.length ? action.addresses.join(", ") : "no addresses"}`;
    return html`Change <strong>${action.user}</strong>:
      ${Object.entries(action.changes ?? {})
        .map(([key, [from, to]]) => `${FIELD_LABELS[key] ?? key} from ${show(from)} to ${show(to)}`)
        .join("; ")}`;
  }

  private _renderReview(d: AccessPolicyState) {
    if (d.errors.length)
      return html`<ul class="problem">
        ${d.errors.map((item) => html`<li>${item}</li>`)}
      </ul>`;
    return html`
      ${d.warnings.length
        ? html`<ul>
            ${d.warnings.map((item) => html`<li><strong>Warning:</strong> ${item}</li>`)}
          </ul>`
        : nothing}
      ${d.actions.length
        ? html`
            <div style="font-weight:600;font-size:13px;">Changes to apply</div>
            <ul>
              ${d.actions.map((action) => html`<li>${this._describe(action)}</li>`)}
            </ul>
            <button class="ha-btn" ?disabled=${this._busy || this._dirty} @click=${this._onApply}>
              Apply changes
            </button>
            ${this._dirty ? html`<span class="muted">Save your edits first.</span>` : nothing}
          `
        : html`<p class="muted">Nothing to apply.</p>`}
    `;
  }

  private _renderKiosks(d: AccessPolicyState) {
    if (!d.kiosks.length || d.errors.length) return nothing;
    return html`
      <div style="overflow-x:auto;">
        <table>
          <thead>
            <tr>
              <th>Kiosk</th>
              <th>Account</th>
              <th>Sign-in</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            ${d.kiosks.map(
              (kiosk) => html`
                <tr>
                  <td>${kiosk.name}</td>
                  <td>${kiosk.user}</td>
                  <td>${kiosk.sign_in === "password" ? "Password" : `Address ${kiosk.address}`}</td>
                  <td>
                    ${kiosk.sign_in === "password" && kiosk.user_id
                      ? html`<button
                          class="ha-btn"
                          ?disabled=${this._busy}
                          @click=${() => this._onIssue(kiosk.name, kiosk.has_password)}
                        >
                          ${kiosk.has_password ? "Replace password" : "Create password"}
                        </button>`
                      : nothing}
                    <button
                      class="ha-btn"
                      ?disabled=${this._busy || this._dirty}
                      @click=${() => this._onRemove(kiosk.name)}
                    >
                      Remove
                    </button>
                  </td>
                </tr>
              `
            )}
          </tbody>
        </table>
      </div>
      ${this._issued
        ? html`
            <div role="status">
              <p>
                Enter these in the settings for <strong>${this._issued.kiosk}</strong> now. The
                password is not shown again.
              </p>
              <pre>${this._issued.username}</pre>
              <pre>${this._issued.password}</pre>
              <button class="ha-btn" @click=${() => (this._issued = null)}>Done</button>
            </div>
          `
        : nothing}
    `;
  }

  private _renderAssign(d: AccessPolicyState) {
    if (d.errors.length)
      return html`<p class="muted">Fix the file below before adding a kiosk here.</p>`;
    const device = this._device;
    const trusted = this._signIn === "trusted_address";
    return html`
      <div style="font-weight:600;font-size:13px;margin-top:12px;">Add a kiosk</div>
      <div class="assign">
        <label>
          Sign-in
          <select
            .value=${this._signIn}
            ?disabled=${this._busy}
            @change=${(e: Event) => (this._signIn = (e.target as HTMLSelectElement).value as typeof this._signIn)}
          >
            <option value="trusted_address">No password, from the device's address</option>
            <option value="password">Generated password</option>
          </select>
        </label>
        ${trusted
          ? html`<label>
              Network device
              <select .value=${this._deviceId} ?disabled=${this._busy} @change=${this._onDevice}>
                <option value="">Choose a device</option>
                ${this._devices.map(
                  (item) => html`<option value=${item.id} ?disabled=${!!item.kiosk}>
                    ${item.name} (${item.address}${item.wired === false ? ", Wi-Fi" : ""})${item.kiosk
                      ? `, used by ${item.kiosk}`
                      : ""}
                  </option>`
                )}
              </select>
            </label>`
          : nothing}
        <label>
          Account
          <select
            .value=${this._accountId}
            ?disabled=${this._busy}
            @change=${(e: Event) => (this._accountId = (e.target as HTMLSelectElement).value)}
          >
            <option value="">Choose an account</option>
            ${this._accounts.map(
              (item) => html`<option value=${item.id} ?disabled=${!!item.reason || !!item.kiosk}>
                ${item.name}${item.is_active ? "" : " (deactivated)"}${item.kiosk
                  ? `, used by ${item.kiosk}`
                  : item.reason
                    ? `, ${item.reason.toLowerCase()}`
                    : ""}
              </option>`
            )}
            <option value=${NEW_ACCOUNT}>Create a new account</option>
          </select>
        </label>
        ${this._accountId === NEW_ACCOUNT
          ? html`<label>
              New account name
              <input
                maxlength="64"
                .value=${this._newAccount}
                @input=${(e: Event) => (this._newAccount = (e.target as HTMLInputElement).value)}
              />
            </label>`
          : nothing}
        <label>
          Kiosk name
          <input
            maxlength="64"
            .value=${this._kioskName}
            @input=${(e: Event) => (this._kioskName = (e.target as HTMLInputElement).value)}
          />
        </label>
        <button class="ha-btn" ?disabled=${this._busy || !this._canAdd} @click=${this._onAdd}>Add kiosk</button>
      </div>
      ${trusted && !this._devices.length
        ? html`<p class="muted">
            No network devices are known yet. Connect UniFi Network in Settings, or add the kiosk in the file below.
          </p>`
        : nothing}
      ${trusted && device
        ? html`<ul>
            ${device.notes.map((note) => html`<li><strong>Warning:</strong> ${note}.</li>`)}
            <li class="muted">
              Anything that holds ${device.address} signs in as this account without a password. Keep the address
              reserved for this device in UniFi.
            </li>
          </ul>`
        : nothing}
      ${this._dirty ? html`<p class="muted">Save or reload your file edits before adding a kiosk.</p>` : nothing}
    `;
  }

  // Shown without kiosks too: removing the last one still needs a restart.
  private _renderProvider(d: AccessPolicyState) {
    if (d.provider.status === "not_needed") return nothing;
    return html`
      <p>${PROVIDER_STATUS[d.provider.status]}</p>
      ${d.provider.status === "not_included" ? html`<pre>${d.provider.include}</pre>` : nothing}
    `;
  }

  render() {
    const d = this._data;
    const error = this._error ? html`<div role="alert" class="problem">${this._error}</div>` : nothing;
    if (!d) return html`<div class="card">${this._error ? error : html`<span class="muted">Loading…</span>`}</div>`;
    return html`
      <div class="card">
        <h3>Kiosks &amp; Access</h3>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Pick a network device and an account to make a kiosk. Adding or removing one changes
          nothing by itself; review the changes, then apply them.
        </p>
        ${this._renderKiosks(d)} ${this._renderAssign(d)} ${error} ${this._renderReview(d)}
        ${this._renderProvider(d)}
        <details ?open=${d.errors.length > 0}>
          <summary>Edit the file directly</summary>
          <p class="muted" style="font-size:12.5px;">
            <code>${d.path}</code> holds the kiosk list and the account settings. The buttons above
            rewrite it, so comments added here are not kept.
          </p>
          <textarea
            aria-label="Access file"
            spellcheck="false"
            .value=${this._draft}
            ?readonly=${this._busy}
            @input=${(e: Event) => (this._draft = (e.target as HTMLTextAreaElement).value)}
          ></textarea>
          <div class="toolbar">
            <button
              class="ha-btn"
              ?disabled=${this._busy || (d.exists && !this._dirty)}
              @click=${() => this._run(() => saveAccessPolicy(this.hass, this._draft, d.sha256))}
            >
              ${d.exists ? "Save file" : "Create file"}
            </button>
            <button class="ha-btn" ?disabled=${this._busy} @click=${this._onReload}>Reload</button>
          </div>
        </details>
      </div>
    `;
  }
}
