import { LitElement, css, html, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import { sharedStyles } from "../styles";
import { navigateToHaPath } from "../nav";
import type { HomeAssistant } from "../types";
import {
  MfaKeys,
  MfaMethod,
  MfaSetupStep,
  addMfaKey,
  answerMfaSetup,
  fetchMfaKeys,
  fetchOwnMfaModules,
  removeMfaKey,
  startMfaSetup,
} from "../data/ha-soc-ws";

const TOTP_MODULE_ID = "totp";
const PROFILE_SECURITY_PATH = "/profile/security";

const SIGN_IN_HELP: Record<MfaMethod, string> = {
  totp_only: "At sign-in, enter the 6-digit code from the authenticator app.",
  touch_only: "At sign-in, touch the YubiKey with the cursor in the code box.",
  either: "At sign-in, enter the 6-digit code, or touch the YubiKey with the cursor in the code box.",
  both: "At sign-in, type the 6-digit code, then touch the YubiKey in the same box.",
};

// The shared host style is for whole tabs; these sit inside one.
const embeddedStyles = [
  sharedStyles,
  css`
    :host {
      padding: 0;
      max-width: none;
      margin: 0;
    }
  `,
];

const errorText = (err: any): string => err?.message ?? String(err);

const errorLine = (message: string | null) =>
  message
    ? html`<div role="alert" style="color:var(--error-color,#db4437);font-size:12.5px;">${message}</div>`
    : nothing;

/** Lists, adds and removes one user's YubiKeys. Fires "mfa-changed" after a change. */
@customElement("ha-soc-mfa-keys")
export class HaSocMfaKeys extends LitElement {
  static styles = embeddedStyles;

  @property({ attribute: false }) hass!: HomeAssistant;
  // Unset means the signed-in user.
  @property({ attribute: false }) userId?: string;

  @state() private _data: MfaKeys | null = null;
  @state() private _label = "";
  @state() private _touch = "";
  @state() private _busy = false;
  @state() private _error: string | null = null;

  connectedCallback(): void {
    super.connectedCallback();
    this._run(() => fetchMfaKeys(this.hass, this.userId), false);
  }

  private async _run(action: () => Promise<MfaKeys>, changed = true): Promise<boolean> {
    this._busy = true;
    this._error = null;
    try {
      this._data = await action();
      if (changed) this.dispatchEvent(new CustomEvent("mfa-changed"));
      return true;
    } catch (err: any) {
      this._error = errorText(err);
      return false;
    } finally {
      this._busy = false;
    }
  }

  // The key ends its code with Enter, which submits the form.
  private async _onAdd(e: Event) {
    e.preventDefault();
    if (this._busy || !this._label.trim() || !this._touch) return;
    const touch = this._touch;
    // A touch code works once, so the box is emptied whatever the answer is.
    this._touch = "";
    if (await this._run(() => addMfaKey(this.hass, touch, this._label.trim(), this.userId))) this._label = "";
  }

  private _onRemove(publicId: string, label: string) {
    if (!confirm(`Remove the YubiKey "${label}"? It can no longer be used to sign in.`)) return;
    this._run(() => removeMfaKey(this.hass, publicId, this.userId));
  }

  render() {
    const d = this._data;
    if (!d) return this._error ? errorLine(this._error) : html`<div class="muted">Loading keys…</div>`;
    return html`
      ${d.keys.length
        ? html`
            <div style="overflow-x:auto;">
              <table>
                <thead>
                  <tr>
                    <th>YubiKey</th>
                    <th>Key ID</th>
                    <th>Last used</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  ${d.keys.map(
                    (key) => html`
                      <tr>
                        <td>${key.label}</td>
                        <td><code>${key.public_id}</code></td>
                        <td>${key.last_used_at ? new Date(key.last_used_at).toLocaleString() : "never"}</td>
                        <td>
                          <button
                            class="ha-btn danger"
                            ?disabled=${this._busy}
                            @click=${() => this._onRemove(key.public_id, key.label)}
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
          `
        : html`<p class="muted" style="font-size:12.5px;">No YubiKey added.</p>`}
      ${d.yubicloud_configured
        ? html`
            <form class="toolbar" style="margin:8px 0 0;" @submit=${this._onAdd}>
              <input
                type="text"
                maxlength="64"
                placeholder="Name, such as Desk key"
                aria-label="Name for the new YubiKey"
                .value=${this._label}
                @input=${(e: Event) => (this._label = (e.target as HTMLInputElement).value)}
              />
              <input
                type="text"
                autocomplete="off"
                autocapitalize="off"
                spellcheck="false"
                placeholder="Click here, then touch the key"
                aria-label="YubiKey touch code"
                style="min-width:240px;"
                ?disabled=${!this._label.trim()}
                .value=${this._touch}
                @input=${(e: Event) => (this._touch = (e.target as HTMLInputElement).value)}
              />
              <button class="ha-btn" ?disabled=${this._busy || !this._label.trim() || !this._touch}>
                ${this._busy ? "Checking…" : "Add key"}
              </button>
            </form>
          `
        : html`<p class="muted" style="font-size:12.5px;">
            To add a YubiKey, the owner must first save YubiCloud credentials in Settings.
          </p>`}
      ${errorLine(this._error)}
    `;
  }
}

/** The signed-in user's own MFA: enroll with Home Assistant's authenticator app module, then add keys. */
@customElement("ha-soc-my-mfa")
export class HaSocMyMfa extends LitElement {
  static styles = embeddedStyles;

  @property({ attribute: false }) hass!: HomeAssistant;

  // null until loaded; undefined when Home Assistant has no authenticator app module.
  @state() private _enrolled: boolean | null | undefined = null;
  @state() private _method: MfaMethod = "totp_only";
  @state() private _step: MfaSetupStep | null = null;
  @state() private _code = "";
  @state() private _busy = false;
  @state() private _error: string | null = null;

  connectedCallback(): void {
    super.connectedCallback();
    this._load();
  }

  private async _load() {
    this._error = null;
    try {
      const [modules, keys] = await Promise.all([fetchOwnMfaModules(this.hass), fetchMfaKeys(this.hass)]);
      this._enrolled = modules.find((m) => m.id === TOTP_MODULE_ID)?.enabled;
      this._method = keys.keys.length ? keys.method : "totp_only";
    } catch (err: any) {
      this._error = errorText(err);
    }
  }

  private _changed() {
    this.dispatchEvent(new CustomEvent("mfa-changed"));
    return this._load();
  }

  private async _onStart() {
    this._busy = true;
    this._error = null;
    this._code = "";
    try {
      this._step = await startMfaSetup(this.hass, TOTP_MODULE_ID);
    } catch (err: any) {
      this._error = errorText(err);
    } finally {
      this._busy = false;
    }
  }

  private async _onConfirm(e: Event) {
    e.preventDefault();
    if (!this._step || this._busy || !this._code.trim()) return;
    this._busy = true;
    this._error = null;
    try {
      const next = await answerMfaSetup(this.hass, this._step.flow_id, this._code.trim());
      this._code = "";
      if (next.type === "create_entry") {
        this._step = null;
        await this._changed();
      } else {
        this._step = next;
        if (next.errors?.base) {
          this._error =
            "That code is not right. Check that the phone and Home Assistant show the same time, then try the next code.";
        }
      }
    } catch (err: any) {
      this._error = errorText(err);
    } finally {
      this._busy = false;
    }
  }

  // An <img> cannot run scripts. Core strips the namespace that a standalone SVG needs.
  private _qrSource(svg: string): string {
    const standalone = svg.includes("xmlns=") ? svg : svg.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"');
    return `data:image/svg+xml,${encodeURIComponent(standalone)}`;
  }

  private _renderSetup(step: MfaSetupStep) {
    const { qr_code: qr, code: secret } = step.description_placeholders ?? {};
    return html`
      <form style="display:flex;flex-direction:column;gap:10px;max-width:420px;" @submit=${this._onConfirm}>
        <div style="font-size:13px;">
          Scan this with your authenticator app, then enter the 6-digit code it shows.
        </div>
        ${qr
          ? html`<img
              src=${this._qrSource(qr)}
              alt="QR code for your authenticator app"
              style="width:200px;height:200px;background:#fff;border-radius:6px;"
            />`
          : nothing}
        <div class="muted" style="font-size:12.5px;">Or enter this key by hand: <code>${secret}</code></div>
        <input
          type="text"
          inputmode="numeric"
          autocomplete="one-time-code"
          maxlength="6"
          placeholder="6-digit code"
          aria-label="6-digit code"
          style="max-width:160px;"
          .value=${this._code}
          @input=${(e: Event) => (this._code = (e.target as HTMLInputElement).value)}
        />
        <div class="toolbar" style="margin:0;">
          <button class="ha-btn" ?disabled=${this._busy || !this._code.trim()}>
            ${this._busy ? "Checking…" : "Turn on"}
          </button>
          <button
            class="ha-btn"
            type="button"
            @click=${() => {
              this._step = null;
              this._error = null;
            }}
          >
            Cancel
          </button>
        </div>
      </form>
    `;
  }

  private _renderBody() {
    if (this._enrolled === null) return this._error ? nothing : html`<div class="muted">Loading…</div>`;
    if (this._enrolled === undefined)
      return html`<p style="font-size:13px;">
        Home Assistant's authenticator app module is not loaded. Check
        <code>auth_mfa_modules</code> in configuration.yaml.
      </p>`;
    if (this._enrolled)
      return html`
        <p style="font-size:13px;">
          <span class="pill good"><span class="dot"></span>authenticator app on</span>
          ${SIGN_IN_HELP[this._method]}
        </p>
        <ha-soc-mfa-keys .hass=${this.hass} @mfa-changed=${() => this._changed()}></ha-soc-mfa-keys>
        <p class="muted" style="font-size:12.5px;">
          To turn the authenticator app off, or to move it to another phone, use
          <a
            href=${PROFILE_SECURITY_PATH}
            @click=${(e: Event) => {
              e.preventDefault();
              navigateToHaPath(PROFILE_SECURITY_PATH);
            }}
            >your Home Assistant profile</a
          >.
        </p>
      `;
    if (this._step) return this._renderSetup(this._step);
    return html`
      <p style="font-size:13px;">
        <span class="pill high"><span class="dot"></span>off</span>
        Your account signs in with a password only.
      </p>
      <button class="ha-btn" ?disabled=${this._busy} @click=${this._onStart}>Set up authenticator app</button>
    `;
  }

  render() {
    return html`
      <div class="card">
        <h3>Your Multi-Factor Sign-in</h3>
        ${this._renderBody()} ${errorLine(this._error)}
      </div>
    `;
  }
}
