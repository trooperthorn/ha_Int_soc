import { html, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import { sharedStyles } from "../styles";
import { HaSocCustomizableView } from "../customizable-view";
import type { LayoutSection } from "../customize";
import { SortState, sortRows, sortableTh } from "../sortable";
import "./mfa-panels";
import "./access-policy-panel";
import {
  HaSocUser,
  MfaOverride,
  RiskResult,
  fetchAccessInfo,
  fetchUsers,
  fetchRisk,
  deactivateUser,
  resetMfa,
  revokeAllSessions,
  setMfaOverride,
  setPassword,
} from "../data/ha-soc-ws";

// Core's admin group id; the server gate keys on admin-group membership, not is_admin (false for a deactivated admin).
const ADMIN_GROUP_ID = "system-admin";

// Worst first, so sorting by MFA groups the accounts that need action.
const MFA_STATE_ORDER: HaSocUser["mfa_state"][] = [
  "missing",
  "out_of_scope",
  "not_assessable",
  "exempt",
  "enrolled",
];

@customElement("ha-soc-users-view")
export class HaSocUsersView extends HaSocCustomizableView {
  protected get viewId() {
    return "users";
  }

  static styles = sharedStyles;

  @state() private _users: HaSocUser[] = [];
  @state() private _risk: Record<string, RiskResult> = {};
  @state() private _loading = true;
  // Non-null when the load failed; rendered distinctly, never an empty table.
  @state() private _error: string | null = null;
  @state() private _busyUserId: string | null = null;
  @state() private _sort: SortState | null = null;
  // In-panel password reset state: open user id, masked value, revoke opt-out, server rejection message.
  @state() private _pwUserId: string | null = null;
  @state() private _pwValue = "";
  @state() private _pwKeepSessions = false;
  @state() private _pwError: string | null = null;
  @state() private _pwNotice: string | null = null;
  // In-panel MFA management state: open user id, revoke opt-out, server rejection message.
  @state() private _mfaUserId: string | null = null;
  @state() private _mfaKeepSessions = false;
  @state() private _mfaError: string | null = null;
  // Owner flag from ha_soc/access/info; false by default and on failure so the buttons fail closed.
  @state() private _isOwner = false;

  connectedCallback(): void {
    super.connectedCallback();
    this._load();
  }

  private async _load() {
    this._loading = true;
    this._error = null;
    try {
      const [users, risk, access] = await Promise.all([
        fetchUsers(this.hass),
        fetchRisk(this.hass),
        fetchAccessInfo(this.hass).catch(() => ({ is_owner: false })),
      ]);
      this._users = users;
      this._risk = risk;
      this._isOwner = !!access.is_owner;
    } catch (err: any) {
      this._error = err?.message ?? String(err);
    } finally {
      this._loading = false;
    }
  }

  // Acting on an admin-group user is owner-only server-side; disabling here only stops dead clicks.
  private _adminTargetLocked(u: HaSocUser): boolean {
    return !this._isOwner && (u.is_owner || u.groups.includes(ADMIN_GROUP_ID));
  }

  private _fmtDate(iso: string | null): string {
    if (!iso) return "never";
    const d = new Date(iso);
    return d.toLocaleString();
  }

  private async _onDeactivate(userId: string) {
    if (!confirm("Deactivate this user? All their sessions will be revoked.")) return;
    this._busyUserId = userId;
    try {
      await deactivateUser(this.hass, userId);
      await this._load();
    } finally {
      this._busyUserId = null;
    }
  }

  private async _onRevokeAll(userId: string) {
    if (!confirm("Revoke every session and long-lived access token for this user? Anything that uses one of those tokens stops working.")) return;
    this._busyUserId = userId;
    try {
      await revokeAllSessions(this.hass, userId);
      await this._load();
    } finally {
      this._busyUserId = null;
    }
  }

  // Opens or closes the in-panel reset row: a masked field, never a plain-text prompt.
  private _onToggleResetPanel(userId: string) {
    this._pwUserId = this._pwUserId === userId ? null : userId;
    this._pwValue = "";
    this._pwKeepSessions = false;
    this._pwError = null;
    this._pwNotice = null;
    this._mfaUserId = null;
  }

  private _onToggleMfaPanel(userId: string) {
    this._mfaUserId = this._mfaUserId === userId ? null : userId;
    this._mfaKeepSessions = false;
    this._mfaError = null;
    this._pwUserId = null;
    this._pwNotice = null;
  }

  // Refreshes the table without the loading state, which would close the open panel.
  private async _refreshUsers() {
    try {
      this._users = await fetchUsers(this.hass);
    } catch (err: any) {
      this._mfaError = err?.message ?? String(err);
    }
  }

  private async _onResetMfa(u: HaSocUser) {
    if (
      !confirm(
        `Reset MFA for ${u.name ?? u.id}? Their authenticator app and YubiKeys stop working, and they can sign in with the password only until they enroll again.`
      )
    )
      return;
    this._busyUserId = u.id;
    this._mfaError = null;
    try {
      const res = await resetMfa(this.hass, u.id, !this._mfaKeepSessions);
      this._pwNotice = `MFA reset for ${u.name ?? u.id}. Sessions revoked: ${res.sessions_revoked}.`;
      this._mfaUserId = null;
      await this._refreshUsers();
    } catch (err: any) {
      this._mfaError = err?.message ?? "Could not reset MFA.";
    } finally {
      this._busyUserId = null;
    }
  }

  private async _onOverride(u: HaSocUser, value: string) {
    this._mfaError = null;
    try {
      await setMfaOverride(this.hass, u.id, (value || null) as MfaOverride | null);
    } catch (err: any) {
      this._mfaError = err?.message ?? "Could not save the override.";
    }
    await this._refreshUsers();
  }

  private _renderMfaPanel(u: HaSocUser) {
    const overridable = !u.is_owner && (u.local_only || !u.is_active);
    const isSelf = u.id === this.hass.user?.id;
    return html`
      <tr>
        <td colspan="7" style="background:rgba(var(--rgb-primary-text-color,0,0,0),0.03);">
          <div style="display:flex;flex-direction:column;gap:12px;max-width:640px;">
            <div style="font-weight:600;font-size:13px;">Multi-factor sign-in for ${u.name ?? u.id}</div>
            ${u.mfa_modules.includes("totp")
              ? html`<ha-soc-mfa-keys
                  .hass=${this.hass}
                  .userId=${u.id}
                  @mfa-changed=${() => this._refreshUsers()}
                ></ha-soc-mfa-keys>`
              : html`<div class="muted" style="font-size:12.5px;line-height:1.5;">
                  No authenticator app is enrolled. The user enrolls it in their own Home
                  Assistant profile, under Security. YubiKeys can be added after that.
                </div>`}
            ${overridable
              ? html`
                  <label class="settings-row">
                    <span>
                      Policy override
                      <span class="muted" style="display:block;font-size:11.5px;"
                        >Applies while the account is local-only or deactivated.</span
                      >
                    </span>
                    <select
                      @change=${(e: Event) => this._onOverride(u, (e.target as HTMLSelectElement).value)}
                    >
                      <option value="" ?selected=${!u.mfa_override}>Follow the policy</option>
                      <option value="exempt" ?selected=${u.mfa_override === "exempt"}>Exempt</option>
                      <option value="required" ?selected=${u.mfa_override === "required"}>MFA required</option>
                    </select>
                  </label>
                `
              : nothing}
            ${isSelf || !(u.mfa_enabled || u.mfa_key_count || u.mfa_locked_seconds)
              ? nothing
              : html`
                  <div class="muted" style="font-size:12.5px;line-height:1.5;">
                    Use Reset MFA when a phone or key is lost. It turns off the authenticator
                    app, removes the YubiKeys, clears a lockout, and signs the user out.
                    Long-lived access tokens are kept.
                  </div>
                  <label
                    style="display:inline-flex;align-items:center;gap:6px;font-size:12.5px;cursor:pointer;"
                  >
                    <input
                      type="checkbox"
                      .checked=${this._mfaKeepSessions}
                      @change=${(e: Event) => (this._mfaKeepSessions = (e.target as HTMLInputElement).checked)}
                    />
                    Keep this user signed in (not recommended if a device is lost)
                  </label>
                  <div class="toolbar" style="margin:0;">
                    <button
                      class="ha-btn danger"
                      ?disabled=${this._busyUserId === u.id}
                      @click=${() => this._onResetMfa(u)}
                    >
                      ${this._busyUserId === u.id ? "Resetting…" : "Reset MFA"}
                    </button>
                  </div>
                `}
            ${this._mfaError
              ? html`<div role="alert" style="color:var(--error-color,#db4437);font-size:12.5px;">
                  ${this._mfaError}
                </div>`
              : nothing}
          </div>
        </td>
      </tr>
    `;
  }

  private _renderMfaCell(u: HaSocUser) {
    const factors = [
      u.mfa_modules.includes("totp") ? "app" : null,
      ...u.mfa_modules.filter((id) => id !== "totp"),
      u.mfa_key_count ? `${u.mfa_key_count} YubiKey${u.mfa_key_count === 1 ? "" : "s"}` : null,
    ].filter(Boolean);
    const pill = (band: string, text: string) =>
      html`<span class="pill ${band}" style="white-space:nowrap;"><span class="dot"></span>${text}</span>`;
    const missing = u.mfa_enabled ? "no YubiKey" : "none";
    return html`
      ${u.mfa_state === "enrolled"
        ? pill("good", "enabled")
        : u.mfa_state === "missing"
          ? pill("high", missing)
          : u.mfa_state === "out_of_scope"
            ? pill("medium", missing)
            : u.mfa_state === "exempt"
              ? pill("info", "exempt")
              : html`<span
                  class="muted"
                  title="Every credential this user has comes from an external auth provider (SSO/header proxy, trusted networks, or a command-line provider). Home Assistant cannot see a second factor enforced upstream, so MFA cannot be assessed for this account."
                  >not assessable</span
                >`}
      ${factors.length ? html`<div class="muted" style="font-size:11.5px;">${factors.join(", ")}</div>` : nothing}
      ${u.mfa_locked_seconds
        ? html`<div><span class="tag cosmetic">locked ${Math.ceil(u.mfa_locked_seconds / 60)} min</span></div>`
        : nothing}
    `;
  }

  private async _onSubmitPassword(userId: string) {
    if (!this._pwValue) return;
    this._busyUserId = userId;
    this._pwError = null;
    this._pwNotice = null;
    try {
      const res = await setPassword(this.hass, userId, this._pwValue, !this._pwKeepSessions);
      this._pwNotice =
        res.sessions_revoked > 0
          ? `Password set. ${res.sessions_revoked} interactive session${
              res.sessions_revoked === 1 ? "" : "s"
            } revoked; long-lived tokens were kept.`
          : this._pwKeepSessions
            ? "Password set. Existing sessions were kept at your request."
            : "Password set. No interactive sessions were active.";
      this._pwUserId = null;
      this._pwValue = "";
      this._pwKeepSessions = false;
    } catch (err: any) {
      // Render the server's rejection reason in the panel.
      this._pwError = err?.message ?? "Could not set the password.";
    } finally {
      this._busyUserId = null;
    }
  }

  // Reset row: masked field, statement of the default session revocation, explicit opt-out for revoke_sessions: false.
  private _renderPasswordPanel(u: HaSocUser) {
    return html`
      <tr>
        <td colspan="7" style="background:rgba(var(--rgb-primary-text-color,0,0,0),0.03);">
          <div style="display:flex;flex-direction:column;gap:8px;max-width:560px;">
            <div style="font-weight:600;font-size:13px;">
              Set a new password for ${u.name ?? u.id}
            </div>
            <div class="muted" style="font-size:12.5px;line-height:1.5;">
              Setting the password also revokes every interactive session this user
              holds, so anyone signed in with the old password is signed out
              immediately. Long-lived access tokens are kept either way. Owner-only
              action, recorded in the audit log.
            </div>
            <input
              type="password"
              autocomplete="new-password"
              placeholder="New password"
              style="max-width:280px;"
              .value=${this._pwValue}
              @input=${(e: Event) => (this._pwValue = (e.target as HTMLInputElement).value)}
            />
            <label
              style="display:inline-flex;align-items:center;gap:6px;font-size:12.5px;cursor:pointer;"
            >
              <input
                type="checkbox"
                .checked=${this._pwKeepSessions}
                @change=${(e: Event) =>
                  (this._pwKeepSessions = (e.target as HTMLInputElement).checked)}
              />
              Also keep this user's current sessions (not recommended: whoever holds
              the old password stays signed in)
            </label>
            ${this._pwError
              ? html`<div style="color:var(--error-color,#db4437);font-size:12.5px;">
                  ${this._pwError}
                </div>`
              : nothing}
            <div class="toolbar" style="margin:0;">
              <button
                class="ha-btn"
                ?disabled=${!this._pwValue || this._busyUserId === u.id}
                @click=${() => this._onSubmitPassword(u.id)}
              >
                ${this._busyUserId === u.id ? "Setting…" : "Set password"}
              </button>
              <button class="ha-btn" @click=${() => this._onToggleResetPanel(u.id)}>Cancel</button>
            </div>
          </div>
        </td>
      </tr>
    `;
  }

  render() {
    if (this._loading) return html`<div class="empty">Loading users…</div>`;
    if (this._error)
      return html`
        <div class="card" style="border:1px solid var(--error-color,#db4437);">
          <h3>Could not load Users &amp; Access</h3>
          <p style="font-size:13px;">${this._error}</p>
          <button class="ha-btn" @click=${() => this._load()}>Retry</button>
        </div>
      `;
    if (!this._users.length) return html`<div class="empty">No users found.</div>`;

    // Accessors live here because Risk needs this._risk; Last login sorts by parsed timestamp, Risk by score.
    const s = this._sort;
    const on = (next: SortState) => {
      this._sort = next;
    };
    const users = sortRows(this._users, s, {
      user: (u) => u.name ?? u.id,
      role: (u) => `${u.is_admin ? "Admin" : "User"}${u.local_only ? " · local only" : ""}`,
      mfa: (u) => MFA_STATE_ORDER.indexOf(u.mfa_state),
      risk: (u) => this._risk[u.id]?.score ?? null,
      last_login: (u) => (u.last_login_at ? Date.parse(u.last_login_at) : null),
      tokens: (u) => u.llat_count,
    });

    const sections: LayoutSection[] = [
      {
        id: "my_mfa",
        title: "Your Multi-Factor Sign-in",
        render: () =>
          html`<ha-soc-my-mfa .hass=${this.hass} @mfa-changed=${() => this._refreshUsers()}></ha-soc-my-mfa>`,
      },
      {
        id: "users",
        title: "Users & Access",
        hideable: false,
        render: () => html`
      <div class="card">
        <h3>Users &amp; Access</h3>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Last login is derived from refresh-token activity — a background token
          refresh looks the same as a fresh interactive login. MFA status follows the
          MFA policy in Settings.
        </p>
        ${this._pwNotice
          ? html`<p class="muted" style="font-size:12.5px;">${this._pwNotice}</p>`
          : nothing}
        <table>
          <thead>
            <tr>
              ${sortableTh("User", "user", s, on)}
              ${sortableTh("Role", "role", s, on)}
              ${sortableTh("MFA", "mfa", s, on)}
              ${sortableTh("Risk", "risk", s, on)}
              ${sortableTh("Last login", "last_login", s, on)}
              ${sortableTh("Tokens", "tokens", s, on)}
              <th></th>
            </tr>
          </thead>
          <tbody>
            ${users.map((u) => {
              const risk = this._risk[u.id];
              return html`
                <tr class=${u.is_active ? "" : "row-disabled"}>
                  <td>
                    <div>${u.name ?? u.id}</div>
                    ${u.is_owner ? html`<span class="tag enforced">owner</span>` : nothing}
                    ${!u.is_active ? html`<span class="tag cosmetic">deactivated</span>` : nothing}
                  </td>
                  <td>${u.is_admin ? "Admin" : "User"}${u.local_only ? " · local only" : ""}</td>
                  <td>
                    ${this._renderMfaCell(u)}
                  </td>
                  <td>
                    ${risk
                      ? html`<span class="pill ${risk.band === "critical" || risk.band === "high" ? "high" : risk.band === "moderate" ? "medium" : "good"}">
                          <span class="dot"></span>${risk.score}
                        </span>`
                      : html`<span class="muted">—</span>`}
                  </td>
                  <td>
                    <div>${this._fmtDate(u.last_login_at)}</div>
                    ${u.last_login_ip ? html`<div class="muted">${u.last_login_ip}</div>` : nothing}
                  </td>
                  <td>
                    ${u.llat_count > 0
                      ? html`<span class="chip">${u.llat_count} long-lived</span>`
                      : html`<span class="muted">none</span>`}
                  </td>
                  <td>
                    <div class="toolbar" style="margin:0;">
                      <button
                        class="ha-btn"
                        ?disabled=${this._busyUserId === u.id || u.is_owner}
                        @click=${() => this._onToggleResetPanel(u.id)}
                      >
                        ${this._pwUserId === u.id ? "Close" : "Reset password"}
                      </button>
                      ${this._isOwner
                        ? html`<button
                            class="ha-btn"
                            ?disabled=${this._busyUserId === u.id}
                            aria-expanded=${this._mfaUserId === u.id ? "true" : "false"}
                            @click=${() => this._onToggleMfaPanel(u.id)}
                          >
                            ${this._mfaUserId === u.id ? "Close" : "MFA"}
                          </button>`
                        : nothing}
                      <button
                        class="ha-btn"
                        ?disabled=${this._busyUserId === u.id || this._adminTargetLocked(u)}
                        title=${this._adminTargetLocked(u)
                          ? "This user is in the admin group; only the account owner can revoke an administrator's sessions."
                          : ""}
                        @click=${() => this._onRevokeAll(u.id)}
                      >
                        Revoke sessions
                      </button>
                      <button
                        class="ha-btn danger"
                        ?disabled=${this._busyUserId === u.id || u.is_owner || this._adminTargetLocked(u)}
                        title=${this._adminTargetLocked(u)
                          ? "This user is in the admin group; only the account owner can deactivate an administrator."
                          : ""}
                        @click=${() => this._onDeactivate(u.id)}
                      >
                        Deactivate
                      </button>
                    </div>
                  </td>
                </tr>
                ${this._pwUserId === u.id ? this._renderPasswordPanel(u) : nothing}
                ${this._mfaUserId === u.id ? this._renderMfaPanel(u) : nothing}
              `;
            })}
          </tbody>
        </table>
      </div>
        `,
      },
    ];
    if (this._isOwner) {
      sections.push({
        id: "access_policy",
        title: "Kiosks & Access File",
        render: () =>
          html`<ha-soc-access-policy
            .hass=${this.hass}
            @access-policy-applied=${() => this._refreshUsers()}
          ></ha-soc-access-policy>`,
      });
    }
    return this._renderSections(sections);
  }
}
