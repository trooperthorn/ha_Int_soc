import { LitElement, html } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import { sharedStyles } from "../styles";
import type { HomeAssistant } from "../types";
import { navigateToHaPath, devicesForIntegrationPath } from "../nav";
import {
  ConnectionTestResult,
  DetectionThresholdTable,
  DiscoveredCandidate,
  GeoDatabaseStatus,
  HaSocSettings,
  UniFiThreatIgnoreRule,
  SecurityOverview,
  discoverContainerCandidates,
  fetchDetectionThresholds,
  fetchGeoStatus,
  fetchSecurityHealth,
  fetchSettings,
  ProbeRestartResult,
  resetDetectionThresholds,
  restartProbe,
  testPiholeConnection,
  testTechnitiumConnection,
  testUnifiNetworkConnection,
  testUnifiProtectConnection,
  testYubicloudConnection,
  updateGeoDatabase,
  updateSettings,
} from "../data/ha-soc-ws";

const MB = 1024 * 1024;
const formatTimestamp = (value: string) => new Date(value).toLocaleString();

const ENTITY_DOMAIN_SOURCE_LABELS: { domain: string; label: string }[] = [
  { domain: "lock", label: "Lock entities (any integration)" },
  { domain: "siren", label: "Siren entities (any integration)" },
  { domain: "valve", label: "Valve entities (any integration)" },
];

const NAMED_INTEGRATION_SOURCE_LABELS: { domain: string; label: string }[] = [
  { domain: "kidde_homesafe", label: "Kidde HomeSafe" },
  { domain: "elkm1", label: "Elk-M1 Security" },
  { domain: "unifiprotect", label: "UniFi Protect" },
  { domain: "keymaster", label: "Keymaster" },
  { domain: "emporia_vue", label: "Emporia Vue" },
];

// Display names for detection rules; an unknown id falls back to the raw id.
const DETECTION_RULE_LABELS: Record<string, string> = {
  brute_force_ip: "Brute force (per source IP)",
  success_after_failures: "Success after failed logins",
  new_ip_login: "Login from a new network",
  off_hours_anomaly: "Off-hours activity burst",
  dormant_revival: "Dormant account revival",
  mass_entity_burst: "Mass entity control burst",
  token_minting_anomaly: "Token minting anomaly",
  disabled_user_activity: "Disabled-user activity",
  privilege_escalation: "Privilege escalation",
};

// The SNMP card's fields: staged in the card and applied together.
type SnmpKey =
  | "snmp_enabled"
  | "snmp_listen_address"
  | "snmp_port"
  | "snmp_username"
  | "snmp_auth_passphrase"
  | "snmp_priv_passphrase";
const SNMP_SECRET_KEYS: ReadonlySet<SnmpKey> = new Set(["snmp_auth_passphrase", "snmp_priv_passphrase"]);

// Settings whose save error the Multi-Factor Sign-in card repeats.
const MFA_SIGN_IN_KEYS: ReadonlySet<keyof HaSocSettings> = new Set([
  "mfa_method",
  "mfa_hardening",
  "yubico_client_id",
  "yubico_api_key",
] as const);

// ha_soc/probe/restart failure reasons, in the owner's terms.
const PROBE_RESTART_REASONS: Record<string, string> = {
  not_supervisor: "This Home Assistant installation has no Supervisor, so there is no add-on to restart",
  hassio_unavailable: "The Supervisor integration is not available",
  no_supervisor_client: "The Supervisor is not reachable",
  probe_not_found: "The HA SOC Probe add-on is not installed",
  restart_failed: "The Supervisor did not restart the add-on",
};

@customElement("ha-soc-settings-view")
export class HaSocSettingsView extends LitElement {
  static styles = sharedStyles;

  @property({ attribute: false }) hass!: HomeAssistant;

  @state() private _settings: HaSocSettings | null = null;
  @state() private _security: SecurityOverview | null = null;
  @state() private _thresholds: DetectionThresholdTable | null = null;
  @state() private _loading = true;
  // Non-null when fetchSettings failed; the sub-loads degrade independently.
  @state() private _error: string | null = null;
  // Non-null when the last immediate save was rejected; shown in a banner.
  @state() private _saveError: string | null = null;
  // The setting that save was for, so a card can repeat the message next to it.
  @state() private _saveErrorKey: keyof HaSocSettings | null = null;

  connectedCallback(): void {
    super.connectedCallback();
    this._load();
  }

  private async _load() {
    this._loading = true;
    this._error = null;
    try {
      this._settings = await fetchSettings(this.hass);
      // Fetched separately: a failure only degrades the Integrations Loaded status, never blocks settings.
      try {
        this._security = await fetchSecurityHealth(this.hass);
      } catch {
        this._security = null;
      }
      // Same isolation: the threshold card degrades to a "could not load" line.
      try {
        this._thresholds = await fetchDetectionThresholds(this.hass);
      } catch {
        this._thresholds = null;
      }
      await this._loadGeo();
    } catch (err: any) {
      // fetchSettings failing must not be swallowed; the page has nothing to show without it.
      this._error = err?.message ?? String(err);
    } finally {
      this._loading = false;
    }
  }

  private async _updateThreshold(rule: string, param: string, value: number | boolean) {
    // Sends only the touched field; the server merges and audits a per-field diff.
    try {
      await updateSettings(this.hass, {
        detection_thresholds: { [rule]: { [param]: value } },
      } as Partial<HaSocSettings>);
      this._saveError = null;
    } catch (e: any) {
      this._saveError = `Could not save the ${rule} threshold: ${e?.message ?? String(e)}`;
      this._saveErrorKey = null;
    }
    this._thresholds = await fetchDetectionThresholds(this.hass);
  }

  private async _resetThresholds() {
    this._thresholds = await resetDetectionThresholds(this.hass);
  }

  // One rule per line: "CIDR [src|dst|either] [high,medium,low,unknown]".
  private _formatIgnoreRules(rules: UniFiThreatIgnoreRule[] | undefined): string {
    return (rules ?? [])
      .map((r) => [r.cidr, r.match, r.severities.join(",")].filter(Boolean).join(" "))
      .join("\n");
  }

  private _parseIgnoreRules(text: string): UniFiThreatIgnoreRule[] {
    return text
      .split("\n")
      .map((line) => line.trim())
      .filter((line) => line && !line.startsWith("#"))
      .map((line) => {
        const [cidr, match, severities] = line.split(/\s+/);
        return {
          cidr,
          match: (match || "either") as UniFiThreatIgnoreRule["match"],
          severities: (severities ? severities.split(",").filter(Boolean) : []) as UniFiThreatIgnoreRule["severities"],
        };
      });
  }

  private _renderUniFiMonitor(s: HaSocSettings) {
    return html`
      <h4 style="margin:16px 0 4px;">Background monitor</h4>
      <p class="muted" style="font-size:12.5px;margin-top:0;">
        Polls the console with the read key to record IPS threat events and client connects,
        disconnects and roams, kept in their own history file. Threat events fire
        <code>ha_soc_unifi_threat</code>; client events fire only for devices you watch in
        Network Devices. Off by default; each poll is three to five requests to the console.
      </p>
      <label class="settings-row">
        <span>Record threat events and client presence</span>
        <input
          type="checkbox"
          .checked=${!!s.unifi_monitor_enabled}
          @change=${(e: Event) => this._update("unifi_monitor_enabled", (e.target as HTMLInputElement).checked)}
        />
      </label>
      <label class="settings-row">
        <span>
          Poll interval (seconds)
          <span class="muted" style="display:block;font-size:11.5px;">30 to 600.</span>
        </span>
        <input
          type="number"
          min="30"
          max="600"
          .value=${String(s.unifi_monitor_interval ?? 60)}
          @change=${(e: Event) =>
            this._update("unifi_monitor_interval", Number((e.target as HTMLInputElement).value))}
        />
      </label>
      <label class="settings-row">
        <span>
          Keep history for (days)
          <span class="muted" style="display:block;font-size:11.5px;">7 to 90. Counts are capped as well.</span>
        </span>
        <input
          type="number"
          min="7"
          max="90"
          .value=${String(s.unifi_history_retention_days ?? 30)}
          @change=${(e: Event) =>
            this._update("unifi_history_retention_days", Number((e.target as HTMLInputElement).value))}
        />
      </label>
      <label class="settings-row" style="align-items:flex-start;">
        <span>
          Threat ignore rules
          <span class="muted" style="display:block;font-size:11.5px;"
            >One per line: an address or CIDR, then optionally <code>src</code>, <code>dst</code> or
            <code>either</code> (the default), then optionally severities such as <code>low,medium</code>
            (all when left out). A matching event is still stored, marked ignored, but fires no event and
            is left out of the counts. Up to 50 rules.</span
          >
        </span>
        <textarea
          rows="4"
          style="min-width:260px;font-family:var(--ha-font-family-code, monospace);"
          placeholder="203.0.113.0/24 src low"
          .value=${this._formatIgnoreRules(s.unifi_threat_ignore_rules)}
          @change=${(e: Event) =>
            this._update("unifi_threat_ignore_rules", this._parseIgnoreRules((e.target as HTMLTextAreaElement).value))}
        ></textarea>
      </label>
    `;
  }

  // Applies immediately like every other tab's toggles; a staged-only change would not survive a tab switch.
  // The SNMP card is the exception (see _applySnmp). Callers are @change handlers that do not
  // await this, so a rejection is shown in the banner instead of being rethrown into nowhere.
  private async _update<K extends keyof HaSocSettings>(key: K, value: HaSocSettings[K]) {
    if (!this._settings) return;
    const previous = this._settings;
    this._settings = { ...this._settings, [key]: value };
    try {
      this._settings = await updateSettings(this.hass, { [key]: value });
      this._saveError = null;
    } catch (e: any) {
      this._settings = previous;
      this._saveError = `Could not save ${String(key)}: ${e?.message ?? String(e)}`;
      this._saveErrorKey = key;
    }
  }

  // SNMP credentials only make sense together. Saving each field on its own deployed a
  // half-rotated credential pair to the Probe for a poll interval, and refused swapping
  // the two passphrases, so the card stages its edits and sends them in one call.
  @state() private _snmpDraft: Partial<Pick<HaSocSettings, SnmpKey>> = {};
  @state() private _snmpApplying = false;
  @state() private _snmpError: string | null = null;

  private _snmpValue<K extends SnmpKey>(key: K): HaSocSettings[K] | undefined {
    if (key in this._snmpDraft) return this._snmpDraft[key] as HaSocSettings[K];
    return this._settings?.[key];
  }

  // undefined drops the key: an emptied passphrase box means "unchanged", and a field
  // typed back to its saved value is no change at all.
  private _stageSnmp<K extends SnmpKey>(key: K, value: HaSocSettings[K] | undefined) {
    const draft: Record<string, unknown> = { ...this._snmpDraft };
    if (value === undefined || (!SNMP_SECRET_KEYS.has(key) && value === this._settings?.[key])) {
      delete draft[key];
    } else {
      draft[key] = value;
    }
    this._snmpDraft = draft as Partial<Pick<HaSocSettings, SnmpKey>>;
    this._snmpError = null;
  }

  private async _applySnmp() {
    if (!this._settings || Object.keys(this._snmpDraft).length === 0) return;
    this._snmpApplying = true;
    this._snmpError = null;
    try {
      this._settings = await updateSettings(this.hass, this._snmpDraft);
      this._snmpDraft = {};
    } catch (e: any) {
      this._snmpError = e?.message ?? String(e);
    } finally {
      this._snmpApplying = false;
    }
  }

  private _discardSnmp() {
    this._snmpDraft = {};
    this._snmpError = null;
  }

  // Per-card open/closed persistence. Default OPEN for every card; a missing
  // or unreadable localStorage entry is treated as open, never as closed.
  @state() private _closedCards: Set<string> = new Set();

  private _cardStorageKey(cardKey: string) {
    return `ha-soc-settings-card-open:${cardKey}`;
  }

  private _isOpen(cardKey: string): boolean {
    if (this._closedCards.has(cardKey)) return false;
    try {
      const stored = localStorage.getItem(this._cardStorageKey(cardKey));
      if (stored === "false") {
        this._closedCards.add(cardKey);
        return false;
      }
    } catch {
      // Ignore: private windows, cleared storage, etc. — default stays open.
    }
    return true;
  }

  private _onToggle(cardKey: string, e: Event) {
    const open = (e.target as HTMLDetailsElement).open;
    if (open) {
      this._closedCards.delete(cardKey);
    } else {
      this._closedCards.add(cardKey);
    }
    try {
      localStorage.setItem(this._cardStorageKey(cardKey), String(open));
    } catch {
      // Ignore: nothing to persist to in this environment.
    }
  }

  // Green = configured (host + credential set), and — where a live status
  // object exists — that it is working. For UniFi Network/Protect, Pi-hole,
  // and Technitium there is no live status field this phase, so Green there
  // means only "configured", not "verified reachable".
  private _statusPill(s: HaSocSettings, kind: "unifi_network" | "unifi_protect" | "pihole" | "technitium" | "snmpv3") {
    let host = false;
    let credential = false;
    let color = "var(--status-critical)";
    let label = "not configured";

    if (kind === "unifi_network") {
      host = !!s.unifi_network_host;
      credential = !!s.unifi_network_api_key_set;
    } else if (kind === "unifi_protect") {
      host = !!s.unifi_protect_host;
      credential = !!s.unifi_protect_api_key_set;
    } else if (kind === "pihole") {
      host = !!s.pihole_host;
      credential = !!s.pihole_api_key_set;
    } else if (kind === "technitium") {
      host = !!s.technitium_host;
      credential = !!s.technitium_api_token_set;
    } else if (kind === "snmpv3") {
      host = !!s.snmp_listen_address && !!s.snmp_username;
      credential = !!s.snmp_auth_passphrase_set && !!s.snmp_priv_passphrase_set;
    }

    if (kind === "snmpv3" && s.snmp_config_error) {
      color = "var(--status-critical)";
      label = "config error";
    } else if (host && credential) {
      color = "var(--status-good)";
      label = "configured";
      if (kind === "snmpv3" && s.snmp_status) {
        if (s.snmp_status.stale) {
          color = "var(--status-warning)";
          label = "no report";
        } else if (s.snmp_status.pending) {
          color = "var(--status-warning)";
          label = "applying";
        } else if (s.snmp_status.error) {
          color = "var(--status-critical)";
          label = "error";
        } else if (s.snmp_status.running) {
          color = "var(--status-good)";
          label = "running";
        } else {
          color = "var(--status-warning)";
          label = s.snmp_status.enabled ? "waiting" : "disabled";
        }
      }
    } else if (host || credential) {
      color = "var(--status-warning)";
      label = "partially configured";
    }

    return html`<span class="pill" style="background:none;" title=${label}
      ><span class="dot" style="background:${color};"></span>${label}</span
    >`;
  }

  // Test Connection buttons: keyed by service name ("unifi_network",
  // "unifi_protect", "pihole", "technitium"). "pending" while in flight.
  @state() private _connectionTests: Map<string, ConnectionTestResult | "pending"> = new Map();

  private async _testConnection(
    service: "unifi_network" | "unifi_protect" | "pihole" | "technitium" | "yubicloud"
  ) {
    this._connectionTests = new Map(this._connectionTests).set(service, "pending");
    let result: ConnectionTestResult;
    try {
      if (service === "unifi_network") result = await testUnifiNetworkConnection(this.hass);
      else if (service === "unifi_protect") result = await testUnifiProtectConnection(this.hass);
      else if (service === "pihole") result = await testPiholeConnection(this.hass);
      else if (service === "yubicloud") result = await testYubicloudConnection(this.hass);
      else result = await testTechnitiumConnection(this.hass);
    } catch (e: any) {
      result = { ok: false, reachable: false, error: e?.message ?? String(e) };
    }
    this._connectionTests = new Map(this._connectionTests).set(service, result);
  }

  private _renderTestConnection(
    service: "unifi_network" | "unifi_protect" | "pihole" | "technitium" | "yubicloud"
  ) {
    const state = this._connectionTests.get(service);
    const pending = state === "pending";
    let resultHtml = html``;
    if (state && state !== "pending") {
      resultHtml = state.reachable
        ? html`<span style="color:var(--status-good);font-size:12.5px;margin-left:8px;">&#x2713; Reachable</span>`
        : html`<span style="color:var(--status-critical);font-size:12.5px;margin-left:8px;"
            >&#x2717; ${state.error ?? "unreachable"}</span
          >`;
    }
    return html`
      <div class="settings-row">
        <button class="ha-btn" ?disabled=${pending} @click=${() => this._testConnection(service)}>
          ${pending ? "Testing…" : "Test connection"}
        </button>
        ${resultHtml}
      </div>
    `;
  }

  // Country lookup database (geoip.py): status line plus an owner-triggered download.
  @state() private _geoStatus: GeoDatabaseStatus | null = null;
  @state() private _geoBusy = false;
  @state() private _geoError: string | null = null;

  private async _loadGeo() {
    // Isolated like the cards above: a failure only hides the status line.
    try {
      this._geoStatus = await fetchGeoStatus(this.hass);
    } catch {
      this._geoStatus = null;
    }
  }

  private async _setGeoLookup(enabled: boolean) {
    await this._update("geo_lookup_enabled", enabled);
    await this._loadGeo();
  }

  private async _downloadGeoDatabase() {
    this._geoBusy = true;
    this._geoError = null;
    try {
      this._geoStatus = await updateGeoDatabase(this.hass);
    } catch (e: any) {
      this._geoError = e?.message ?? String(e);
    } finally {
      this._geoBusy = false;
    }
  }

  private _renderGeoCard(s: HaSocSettings) {
    const status = this._geoStatus;
    const database = status?.available
      ? `${status.month}, ${status.ranges.toLocaleString()} IPv4 ranges` +
        (status.updated_at ? `, downloaded ${formatTimestamp(status.updated_at)}` : "")
      : "Not downloaded";
    return html`
      <details class="card" ?open=${this._isOpen("geo-lookup")} @toggle=${(e: Event) => this._onToggle("geo-lookup", e)}>
        <summary class="card-summary"><h3>Login and Threat Origins</h3></summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          <span class="tag cosmetic">approximate</span> Shows, on the Overview and to the owner
          only, which countries sign-ins, failed sign-ins and UniFi threats come from. Countries
          come from a database of address ranges: VPNs, mobile carriers and relays often place an
          address in the wrong country.
        </p>
        <label class="settings-row">
          <span>
            Locate addresses with the DB-IP country database
            <span class="muted" style="display:block;font-size:11.5px;"
              >Off by default. While on, HA SOC downloads DB-IP's free monthly IP-to-Country Lite
              file from download.db-ip.com when you press Download, and looks up countries on this
              instance. No address is ever sent anywhere. Turning this off stops every lookup.</span
            >
          </span>
          <input
            type="checkbox"
            .checked=${s.geo_lookup_enabled}
            @change=${(e: Event) => this._setGeoLookup((e.target as HTMLInputElement).checked)}
          />
        </label>
        <div class="settings-row">
          <span>Database: ${database}</span>
          <button
            class="ha-btn"
            ?disabled=${!s.geo_lookup_enabled || this._geoBusy}
            @click=${() => this._downloadGeoDatabase()}
          >
            ${this._geoBusy ? "Downloading…" : status?.available ? "Refresh" : "Download"}
          </button>
        </div>
        ${this._geoError
          ? html`<p style="color:var(--status-critical);font-size:12.5px;">&#x2717; ${this._geoError}</p>`
          : html``}
        <p class="muted" style="font-size:11.5px;">
          IP geolocation by
          <a href="https://db-ip.com" target="_blank" rel="noopener noreferrer">DB-IP</a>, licensed
          under CC BY 4.0. Refresh monthly to keep it current.
        </p>
      </details>
    `;
  }

  // Restart Probe add-on: single-key Map ("probe") mirroring the Test
  // Connection pending/result pattern above.
  @state() private _probeRestart: Map<string, ProbeRestartResult | "pending"> = new Map();

  private async _restartProbe() {
    this._probeRestart = new Map(this._probeRestart).set("probe", "pending");
    let result: ProbeRestartResult;
    try {
      result = await restartProbe(this.hass);
    } catch (e: any) {
      result = { ok: false, reason: "restart_failed", error: e?.message ?? String(e) };
    }
    this._probeRestart = new Map(this._probeRestart).set("probe", result);
  }

  private _renderProbeRestart() {
    const state = this._probeRestart.get("probe");
    const pending = state === "pending";
    let resultHtml = html``;
    if (state && state !== "pending") {
      resultHtml = state.ok
        ? html`<span style="color:var(--status-good);font-size:12.5px;"
            >&#x2713; Restart requested</span
          >`
        : html`<span style="color:var(--status-critical);font-size:12.5px;"
            >&#x2717; ${state.error ??
            (state.reason ? PROBE_RESTART_REASONS[state.reason] ?? state.reason : "restart failed")}</span
          >`;
    }
    return html`
      <div class="probe-error-actions">
        <button class="ha-btn" ?disabled=${pending} @click=${() => this._restartProbe()}>
          ${pending ? "Restarting…" : "Restart Probe add-on"}
        </button>
        <span class="muted" style="font-size:12px;"
          >Or restart it yourself: Settings → Add-ons → HA SOC Probe → Restart.</span
        >
        ${resultHtml}
      </div>
    `;
  }

  // Discover candidates: keyed by service name ("pihole", "technitium").
  @state() private _discoverCandidates: Map<string, DiscoveredCandidate[] | "pending"> = new Map();

  private async _discover(service: "pihole" | "technitium") {
    this._discoverCandidates = new Map(this._discoverCandidates).set(service, "pending");
    try {
      const result = await discoverContainerCandidates(this.hass);
      this._discoverCandidates = new Map(this._discoverCandidates).set(service, result[service]);
    } catch {
      this._discoverCandidates = new Map(this._discoverCandidates).set(service, []);
    }
  }

  private _renderDiscover(service: "pihole" | "technitium", hostKey: "pihole_host" | "technitium_host") {
    const state = this._discoverCandidates.get(service);
    const pending = state === "pending";
    let listHtml = html``;
    if (state && state !== "pending") {
      if (state.length === 0) {
        listHtml = html`<div class="muted" style="font-size:11.5px;margin-top:4px;">
          No candidates found — run a network scan from the Scanner tab first, or make sure
          Network Scan is enabled in Settings.
        </div>`;
      } else {
        listHtml = html`
          <div style="margin-top:4px;display:flex;flex-wrap:wrap;gap:6px;">
            ${state.map(
              (c) => html`
                <span
                  class="pill clickable"
                  style="background:none;cursor:pointer;"
                  title="Confidence: ${c.confidence}"
                  @click=${() => this._update(hostKey, c.ip)}
                  >${c.ip} <span class="muted" style="font-size:10.5px;">(${c.confidence})</span></span
                >
              `
            )}
          </div>
        `;
      }
    }
    return html`
      <div style="margin-top:4px;">
        <button class="ha-btn" ?disabled=${pending} @click=${() => this._discover(service)}>
          ${pending ? "Discovering…" : "Discover"}
        </button>
        ${listHtml}
      </div>
    `;
  }

  private _updateSecuritySource(domain: string, enabled: boolean) {
    if (!this._settings) return;
    this._update("security_sources_enabled", { ...this._settings.security_sources_enabled, [domain]: enabled });
  }

  // Secrets are never pre-filled; an untouched empty field never fires @change, so it cannot clear a secret.
  private _renderSecretField(
    label: string,
    key:
      | "nvd_api_key"
      | "github_token"
      | "unifi_network_api_key"
      | "unifi_network_write_api_key"
      | "unifi_protect_api_key"
      | "pihole_api_key"
      | "technitium_api_token"
      | "yubico_api_key"
      | "snmp_auth_passphrase"
      | "snmp_priv_passphrase",
    isSet: boolean
  ) {
    return html`
      <label class="settings-row">
        <span>${label}</span>
        <input
          type="password"
          placeholder=${isSet ? "configured — type to replace" : "unset"}
          @change=${(e: Event) => {
            const v = (e.target as HTMLInputElement).value;
            this._update(key, v ? v : null);
          }}
        />
      </label>
    `;
  }

  private _renderIntegrationRow(domain: string, label: string) {
    const s = this._settings!;
    const rows = this._security?.integrations.filter((i) => i.domain === domain) ?? [];
    const installed = rows.some((r) => r.installed);
    const bad = rows.some((r) => r.installed && r.state !== "loaded");
    const entryId = rows.find((r) => r.installed)?.entry_id ?? null;
    const statusText = !installed ? "not installed" : bad ? rows.find((r) => r.state !== "loaded")!.state : "loaded";

    return html`
      <div class="settings-row">
        <span>${label}</span>
        <span
          class="muted ${installed && entryId ? "clickable" : ""}"
          style="font-size:12px;${bad ? "color:var(--error-color,#db4437);" : ""}"
          title=${installed && entryId ? "View in Home Assistant's Devices page" : ""}
          @click=${() => installed && entryId && navigateToHaPath(devicesForIntegrationPath(entryId))}
          >${statusText}</span
        >
        <input
          type="checkbox"
          .checked=${s.security_sources_enabled?.[domain] ?? true}
          @change=${(e: Event) => this._updateSecuritySource(domain, (e.target as HTMLInputElement).checked)}
        />
      </div>
    `;
  }

  private _renderMfaSignInCard(s: HaSocSettings) {
    const touchReady = !!s.yubico_client_id && !!s.yubico_api_key_set;
    return html`
      <details class="card" ?open=${this._isOpen("mfa-sign-in")} @toggle=${(e: Event) => this._onToggle("mfa-sign-in", e)}>
        <summary class="card-summary"><h3>Multi-Factor Sign-in</h3></summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Adds checks to Home Assistant's own authenticator app step. Until HA SOC has
          loaded after a restart, and whenever it is not running, the 6-digit code alone
          is accepted.
        </p>
        <label class="settings-row">
          <span>
            Sign-in method
            <span class="muted" style="display:block;font-size:11.5px;"
              >Applies to accounts that have a YubiKey. Other accounts keep using the 6-digit
              code.${touchReady ? "" : " Touch codes need the YubiCloud credentials below."}</span
            >
          </span>
          <select
            .value=${s.mfa_method}
            @change=${(e: Event) =>
              this._update("mfa_method", (e.target as HTMLSelectElement).value as HaSocSettings["mfa_method"])}
          >
            <option value="totp_only">6-digit code</option>
            <option value="touch_only" ?disabled=${!touchReady}>YubiKey touch</option>
            <option value="either" ?disabled=${!touchReady}>6-digit code or YubiKey touch</option>
            <option value="both" ?disabled=${!touchReady}>6-digit code and YubiKey touch</option>
          </select>
        </label>
        <label class="settings-row">
          <span>
            Hardening
            <span class="muted" style="display:block;font-size:11.5px;"
              >Enforced refuses a 6-digit code that was already used, and locks code entry for 5
              minutes after 5 wrong codes, doubling up to 1 hour. The sign-in page can only say
              that the code is invalid. Partial raises detections and blocks nothing.</span
            >
          </span>
          <select
            .value=${s.mfa_hardening}
            @change=${(e: Event) =>
              this._update("mfa_hardening", (e.target as HTMLSelectElement).value as HaSocSettings["mfa_hardening"])}
          >
            <option value="off">Off</option>
            <option value="partial">Partial: report only</option>
            <option value="enforced">Enforced</option>
          </select>
        </label>
        <h4 style="margin:16px 0 4px;">YubiCloud</h4>
        <p class="muted" style="font-size:12.5px;margin-top:0;">
          Yubico's online service checks touch codes. Each sign-in with a key sends it the
          one-time touch code and nothing about the user. Get a client ID and API key at
          <code>upgrade.yubico.com/getapikey</code>. If the service cannot be reached, the 6-digit
          code alone is accepted and a detection is raised. To change saved credentials, first set
          the sign-in method to 6-digit code.
        </p>
        <label class="settings-row">
          <span>Client ID</span>
          <input
            type="text"
            inputmode="numeric"
            placeholder="unset"
            .value=${s.yubico_client_id ?? ""}
            @change=${(e: Event) =>
              this._update("yubico_client_id", (e.target as HTMLInputElement).value.trim() || null)}
          />
        </label>
        ${this._renderSecretField("API key", "yubico_api_key", !!s.yubico_api_key_set)}
        ${this._saveError && this._saveErrorKey && MFA_SIGN_IN_KEYS.has(this._saveErrorKey)
          ? html`<div role="alert" style="color:var(--error-color,#db4437);font-size:12.5px;margin:8px 0;">
              ${this._saveError}
            </div>`
          : ""}
        ${this._renderTestConnection("yubicloud")}
      </details>
    `;
  }

  private _renderThresholdsCard(s: HaSocSettings) {
    return html`
      <details class="card" ?open=${this._isOpen("detection-thresholds")} @toggle=${(e: Event) => this._onToggle("detection-thresholds", e)}>
        <summary class="card-summary"><h3>Detection Thresholds</h3></summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Every detection rule's tunable parameters, each accepted only within the
          range shown. The secure defaults are the most sensitive values that do not
          alert on ordinary same-network activity - they miss the fewest attacks, at
          the cost of more alerts. Changes apply from the next analysis pass and are
          audited with a per-field diff.
        </p>
        <label class="settings-row">
          <span>
            Evidence retention (days)
            <span class="muted" style="display:block;font-size:11.5px;"
              >Resolved detections and resolved/dismissed findings older than this are
              pruned; open and acknowledged items never expire.</span
            >
          </span>
          <input
            type="number"
            min="30"
            max="3650"
            .value=${String(s.evidence_retention_days)}
            @change=${(e: Event) =>
              this._update("evidence_retention_days", Number((e.target as HTMLInputElement).value))}
          />
        </label>
        ${!this._thresholds
          ? html`<p class="muted" style="font-size:12.5px;">Could not load the threshold table.</p>`
          : Object.entries(this._thresholds).map(
              ([rule, params]) => html`
                <h4
                  style="margin:16px 0 4px;font-size:12px;text-transform:uppercase;letter-spacing:0.03em;color:var(--secondary-text-color);"
                >
                  ${DETECTION_RULE_LABELS[rule] ?? rule}
                </h4>
                ${Object.entries(params).map(([param, spec]) =>
                  spec.type === "bool"
                    ? html`
                        <label class="settings-row">
                          <span>
                            ${param}
                            <span class="muted" style="display:block;font-size:11.5px;"
                              >secure default: ${spec.default ? "on" : "off"}</span
                            >
                          </span>
                          <input
                            type="checkbox"
                            .checked=${Boolean(spec.value)}
                            @change=${(e: Event) =>
                              this._updateThreshold(rule, param, (e.target as HTMLInputElement).checked)}
                          />
                        </label>
                      `
                    : html`
                        <label class="settings-row">
                          <span>
                            ${param}
                            <span class="muted" style="display:block;font-size:11.5px;"
                              >${spec.min} to ${spec.max}, secure default ${spec.default}</span
                            >
                          </span>
                          <input
                            type="number"
                            min=${String(spec.min)}
                            max=${String(spec.max)}
                            step=${spec.type === "float" ? "any" : "1"}
                            .value=${String(spec.value)}
                            @change=${(e: Event) =>
                              this._updateThreshold(rule, param, Number((e.target as HTMLInputElement).value))}
                          />
                        </label>
                      `
                )}
              `
            )}
        <div class="toolbar" style="margin-top:12px;">
          <span class="spacer"></span>
          <button class="ha-btn" @click=${this._resetThresholds}>Reset to secure defaults</button>
        </div>
      </details>
    `;
  }

  // Staged like the other SNMP fields; the box empties once the change is applied.
  private _renderSnmpSecretField(
    label: string,
    key: "snmp_auth_passphrase" | "snmp_priv_passphrase",
    isSet: boolean
  ) {
    return html`
      <label class="settings-row">
        <span>${label}</span>
        <input
          type="password"
          autocomplete="new-password"
          placeholder=${isSet ? "configured, type to replace" : "unset"}
          .value=${(this._snmpDraft[key] as string | undefined) ?? ""}
          @input=${(e: Event) => {
            const v = (e.target as HTMLInputElement).value;
            this._stageSnmp(key, v ? v : undefined);
          }}
        />
      </label>
    `;
  }

  private _renderSnmpApply() {
    const dirty = Object.keys(this._snmpDraft).length > 0;
    return html`
      <div class="probe-error-actions" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:8px 0;">
        <button
          class="ha-btn"
          ?disabled=${!dirty || this._snmpApplying}
          @click=${() => this._applySnmp()}
        >
          ${this._snmpApplying ? "Applying…" : "Apply SNMP settings"}
        </button>
        <button
          class="ha-btn"
          ?disabled=${!dirty || this._snmpApplying}
          @click=${() => this._discardSnmp()}
        >
          Discard
        </button>
        ${dirty && !this._snmpApplying
          ? html`<span class="muted" style="font-size:12px;"
              >Not applied yet. The fields are sent together, so a passphrase rotation never
              reaches the Probe half done.</span
            >`
          : ""}
      </div>
      ${this._snmpError
        ? html`
            <div class="probe-error-notice" role="alert">
              <div class="probe-error-text">${this._snmpError}</div>
              <p class="probe-error-hint">Nothing was saved. Correct the field named above and apply again.</p>
            </div>
          `
        : ""}
    `;
  }

  private _renderSnmpStatus(s: HaSocSettings) {
    const status = s.snmp_status;
    const configError = s.snmp_config_error
      ? html`
          <div class="probe-error-notice" role="alert">
            <div class="probe-error-text">${s.snmp_config_error}</div>
            <p class="probe-error-hint">
              The saved SNMP configuration cannot be used, so HA SOC is telling the Probe to keep
              SNMP off until it is corrected above.
            </p>
          </div>
        `
      : "";
    if (!status) {
      return html`${configError}
        <p class="muted" style="font-size:12px;">No SNMP status has been reported by the Probe yet.</p>`;
    }
    const where = `${status.listen_address}:${status.port}`;
    const summary = status.error
      ? status.running
        ? `running the previous configuration on ${where}; the latest was not applied: ${status.error}`
        : `not running: ${status.error}`
      : status.running
        ? `running on ${where}`
        : status.enabled
          ? "enabled, waiting for snmpd"
          : "disabled";
    const showNotice = (!!status.error && !status.pending) || !!status.stale;
    return html`
      ${configError}
      <p class="muted" style="font-size:12px;">
        Probe status: ${summary}.
        ${status.reported_at ? ` Last report ${formatTimestamp(status.reported_at)}.` : ""}
        ${status.pending && !status.stale
          ? " The Probe has not reported on the latest saved configuration yet; it checks every 30 seconds."
          : ""}
      </p>
      ${showNotice
        ? html`
            <div class="probe-error-notice">
              <div class="probe-error-text">
                ${status.stale
                  ? "The Probe has stopped reporting SNMP status, so the status above may be out of date."
                  : status.error}
              </div>
              <p class="probe-error-hint">
                ${status.stale
                  ? "The HA SOC Probe add-on may be stopped, or its SNMP supervisor may be stuck. Restarting the add-on restarts the supervisor."
                  : "This message comes from the Probe. If it names a setting, correct it and apply again. Otherwise restart the add-on, and if the error persists, read the add-on's log (Settings, Add-ons, HA SOC Probe, Log)."}
              </p>
              ${this._renderProbeRestart()}
            </div>
          `
        : ""}
    `;
  }

  render() {
    if (this._loading) return html`<div class="empty">Loading settings…</div>`;
    if (this._error || !this._settings) {
      return html`
        <div class="card" style="border:1px solid var(--error-color,#db4437);">
          <h3>Could not load Settings</h3>
          <p style="font-size:13px;">${this._error ?? "The server returned no settings."}</p>
          <button class="ha-btn" @click=${() => this._load()}>Retry</button>
        </div>
      `;
    }
    const s = this._settings;

    return html`
      ${!s.github_token_set
        ? html`
            <div
              style="background:#fdf6d8;color:#6b5300;border:1px solid #e8d071;border-radius:8px;padding:12px 16px;margin-bottom:16px;font-size:13.5px;line-height:1.5;"
            >
              <strong>No GitHub API key configured.</strong> The Integration Security tab
              can still classify every integration and run local checks, but the
              GitHub-derived provenance signals — release vs. branch, identity assurance,
              maintenance recency, popularity, and archived status — stay
              <em>“not collected”</em> until a token is set below. A token also raises
              GitHub's rate limit from 60 to 5,000 requests/hour.
            </div>
          `
        : ""}

      ${this._saveError
        ? html`
            <div
              class="probe-error-notice"
              role="alert"
              style="position:sticky;top:0;z-index:2;margin-bottom:16px;"
            >
              <div class="probe-error-text">${this._saveError}</div>
              <div class="probe-error-actions">
                <button class="ha-btn" @click=${() => (this._saveError = null)}>Dismiss</button>
              </div>
            </div>
          `
        : ""}

      <div class="settings-grid">
        <div class="card" style="grid-column:1/-1;">
          <div class="settings-row" style="border-bottom:none;padding-top:0;">
            <span>
              <h3 style="margin:0;">External Connections</h3>
              <span class="muted" style="display:block;font-size:11.5px;margin-top:4px;"
                >Informational master switch for this phase only — it does not gate any
                integration's runtime behavior yet.
                ${s.external_connections_changed_at
                  ? html`${s.external_connections_enabled ? "Enabled" : "Disabled"}
                    ${formatTimestamp(s.external_connections_changed_at)}`
                  : "never changed"}</span
              >
            </span>
            <label style="display:flex;align-items:center;gap:6px;">
              <span>Enable external connections</span>
              <input
                type="checkbox"
                .checked=${s.external_connections_enabled}
                @change=${(e: Event) =>
                  this._update("external_connections_enabled", (e.target as HTMLInputElement).checked)}
              />
            </label>
          </div>
        </div>

      <details class="card" ?open=${this._isOpen("access-control")} @toggle=${(e: Event) => this._onToggle("access-control", e)}>
        <summary class="card-summary"><h3>Access Control</h3></summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          <span class="tag enforced">enforced</span> Checked server-side on every
          <code>ha_soc/*</code> command, not just on whether the panel is visible in the
          sidebar — a locked-out admin still sees the SOC panel entry (Home Assistant's
          sidebar has no finer-grained hook than admin/non-admin) but every request it
          makes is rejected until this is opened up.
        </p>
        <label class="settings-row">
          <span>Who can use this panel</span>
          <select
            .value=${s.access_level}
            @change=${(e: Event) =>
              this._update("access_level", (e.target as HTMLSelectElement).value as HaSocSettings["access_level"])}
          >
            <option value="owner_only">Account owner only</option>
            <option value="owner_and_admins">Owner and all administrators</option>
          </select>
        </label>
      </details>

      <details class="card" ?open=${this._isOpen("mfa-policy")} @toggle=${(e: Event) => this._onToggle("mfa-policy", e)}>
        <summary class="card-summary"><h3>MFA Policy</h3></summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Home Assistant cannot <em>require</em> a second factor at sign-in. HA SOC can
          <span class="tag cosmetic">report</span> accounts without one, or
          <span class="tag enforced">deactivate</span> them after a grace period. The owner
          account is reported too, but never deactivated.
        </p>
        <label class="settings-row">
          <span>Accounts the policy covers</span>
          <select
            .value=${s.mfa_policy_scope}
            @change=${(e: Event) =>
              this._update("mfa_policy_scope", (e.target as HTMLSelectElement).value as HaSocSettings["mfa_policy_scope"])}
          >
            <option value="admins">Administrators</option>
            <option value="all_users">All users</option>
          </select>
        </label>
        <label class="settings-row">
          <span>
            Exempt local-only accounts
            <span class="muted" style="display:block;font-size:11.5px;"
              >Does not cover administrators. Set an override for a single account in Users.</span
            >
          </span>
          <input
            type="checkbox"
            .checked=${s.mfa_exempt_local_only}
            @change=${(e: Event) => this._update("mfa_exempt_local_only", (e.target as HTMLInputElement).checked)}
          />
        </label>
        <label class="settings-row">
          <span>
            Exempt deactivated accounts
            <span class="muted" style="display:block;font-size:11.5px;"
              >Turn off to have them reported before anyone reactivates them.</span
            >
          </span>
          <input
            type="checkbox"
            .checked=${s.mfa_exempt_deactivated}
            @change=${(e: Event) => this._update("mfa_exempt_deactivated", (e.target as HTMLInputElement).checked)}
          />
        </label>
        <label class="settings-row">
          <span>When a covered account has no MFA</span>
          <select
            .value=${s.mfa_policy}
            @change=${(e: Event) =>
              this._update("mfa_policy", (e.target as HTMLSelectElement).value as HaSocSettings["mfa_policy"])}
          >
            <option value="audit_only">Report in Repairs only</option>
            <option value="auto_deactivate">Deactivate after grace period</option>
          </select>
        </label>
        <label class="settings-row">
          <span>Grace period (days)</span>
          <input
            type="number"
            min="1"
            max="365"
            .value=${String(s.mfa_grace_period_days)}
            ?disabled=${s.mfa_policy !== "auto_deactivate"}
            @change=${(e: Event) =>
              this._update("mfa_grace_period_days", Number((e.target as HTMLInputElement).value))}
          />
        </label>
      </details>

      ${this._renderMfaSignInCard(s)}

      <details class="card" ?open=${this._isOpen("vulnerability-scanning")} @toggle=${(e: Event) => this._onToggle("vulnerability-scanning", e)}>
        <summary class="card-summary"><h3>Device Vulnerability Scanning</h3></summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          <span class="tag cosmetic">best-effort</span> CVE correlation is a heuristic
          vendor/model match against NVD, not a confirmed exploit — absence of a match is
          not evidence a device is secure.
        </p>
        <label class="settings-row">
          <span>
            Look up device CVEs against NIST's NVD
            <span class="muted" style="display:block;font-size:11.5px;"
              >While on, device manufacturer and model strings are sent to
              NIST's NVD (the U.S. National Vulnerability Database) to find
              candidate CVEs. Turning this off stops that lookup entirely.</span
            >
          </span>
          <input
            type="checkbox"
            .checked=${s.nvd_lookups_enabled}
            @change=${(e: Event) =>
              this._update("nvd_lookups_enabled", (e.target as HTMLInputElement).checked)}
          />
        </label>
        ${this._renderSecretField(
          "NVD API key (optional — raises the public rate limit)",
          "nvd_api_key",
          !!s.nvd_api_key_set
        )}
      </details>

      ${this._renderGeoCard(s)}

      ${this._renderThresholdsCard(s)}

      <details class="card" ?open=${this._isOpen("integration-security-provenance")} @toggle=${(e: Event) => this._onToggle("integration-security-provenance", e)}>
        <summary class="card-summary"><h3>Integration Security (Provenance)</h3></summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          A <strong>provenance</strong> signal, not a safety verdict — it reflects how much
          is known about where an integration's code comes from, never that the code is safe
          to run. A GitHub token (a fine-grained token with public read access is enough)
          lets the Integration Security tab collect release, signing, maintenance,
          popularity, and archived-status signals for integrations with a known GitHub repo.
        </p>
        ${this._renderSecretField("GitHub API token (optional)", "github_token", !!s.github_token_set)}
      </details>

      <details class="card" ?open=${this._isOpen("unifi-network")} @toggle=${(e: Event) => this._onToggle("unifi-network", e)}>
        <summary class="card-summary"><h3>UniFi Network</h3>${this._statusPill(s, "unifi_network")}</summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Connects directly to a UniFi console over your LAN with a
          <strong>local API key</strong> (UniFi OS → Settings → Control Plane →
          Integrations) to populate the <strong>Network</strong> tab — status, WAN
          throughput, clients, and network devices. Read-only with this key; nothing is
          changed on the controller unless write-back below is enabled with its own key, and
          no data leaves your network.
        </p>
        ${this._renderTestConnection("unifi_network")}
        <label class="settings-row">
          <span>Controller host or IP</span>
          <input
            type="text"
            placeholder="e.g. 192.168.1.1"
            .value=${s.unifi_network_host ?? ""}
            @change=${(e: Event) => {
              const v = (e.target as HTMLInputElement).value.trim();
              this._update("unifi_network_host", v ? v : null);
            }}
          />
        </label>
        ${this._renderSecretField("Local API key", "unifi_network_api_key", !!s.unifi_network_api_key_set)}
        <label class="settings-row">
          <span>
            <span class="tag enforced">enforced</span> Allow suggestion write-back
            <span class="muted" style="display:block;font-size:11.5px;"
              >Lets the owner apply a Network Security suggestion (disable a broad ACL rule or
              Firewall Policy) and contain a client (create, then later delete, marked firewall
              policies and ACL rules for its MAC) from the panel. Uses the separate write key
              below, never the read key; each change is audited. Off by default.</span
            >
          </span>
          <input
            type="checkbox"
            .checked=${s.unifi_network_write_enabled}
            @change=${(e: Event) =>
              this._update("unifi_network_write_enabled", (e.target as HTMLInputElement).checked)}
          />
        </label>
        ${this._renderSecretField(
          "Write-scoped API key (write-back only)",
          "unifi_network_write_api_key",
          !!s.unifi_network_write_api_key_set
        )}
        <label class="settings-row">
          <span>
            Verify TLS certificate
            <span class="muted" style="display:block;font-size:11.5px;"
              >On by default. Turn it off only for a console that uses its self-signed certificate.</span
            >
          </span>
          <input
            type="checkbox"
            .checked=${s.unifi_network_verify_ssl}
            @change=${(e: Event) =>
              this._update("unifi_network_verify_ssl", (e.target as HTMLInputElement).checked)}
          />
        </label>
        ${this._renderUniFiMonitor(s)}
      </details>

      <details class="card" ?open=${this._isOpen("unifi-protect")} @toggle=${(e: Event) => this._onToggle("unifi-protect", e)}>
        <summary class="card-summary"><h3>UniFi Protect</h3>${this._statusPill(s, "unifi_protect")}</summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          A second local API key for a UniFi Protect console, surfaced as a compact
          camera-status card on the Network tab. Same local-only, read-only posture as
          Network above.
        </p>
        ${this._renderTestConnection("unifi_protect")}
        <label class="settings-row">
          <span>Protect host or IP</span>
          <input
            type="text"
            placeholder="e.g. 192.168.1.1"
            .value=${s.unifi_protect_host ?? ""}
            @change=${(e: Event) => {
              const v = (e.target as HTMLInputElement).value.trim();
              this._update("unifi_protect_host", v ? v : null);
            }}
          />
        </label>
        ${this._renderSecretField("Local API key", "unifi_protect_api_key", !!s.unifi_protect_api_key_set)}
        <label class="settings-row">
          <span>
            Verify TLS certificate
            <span class="muted" style="display:block;font-size:11.5px;"
              >On by default. Turn it off only for a console that uses its self-signed certificate.</span
            >
          </span>
          <input
            type="checkbox"
            .checked=${s.unifi_protect_verify_ssl}
            @change=${(e: Event) =>
              this._update("unifi_protect_verify_ssl", (e.target as HTMLInputElement).checked)}
          />
        </label>
      </details>

      <details class="card" ?open=${this._isOpen("pihole")} @toggle=${(e: Event) => this._onToggle("pihole", e)}>
        <summary class="card-summary"><h3>Pi-hole</h3>${this._statusPill(s, "pihole")}</summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Connects directly to a Pi-hole v6 instance over your LAN with its
          <strong>app password</strong> (Pi-hole → Settings → API → App password) to
          populate the <strong>Network Security</strong> tab's DNS section — blocking
          status, query totals, and whether the IoT subnet below has its own Pi-hole
          client group. Read-only; nothing is ever toggled or reassigned on Pi-hole.
        </p>
        ${this._renderTestConnection("pihole")}
        <label class="settings-row">
          <span>Pi-hole host or IP</span>
          <input
            type="text"
            placeholder="e.g. pi.hole or 192.168.1.5"
            .value=${s.pihole_host ?? ""}
            @change=${(e: Event) => {
              const v = (e.target as HTMLInputElement).value.trim();
              this._update("pihole_host", v ? v : null);
            }}
          />
        </label>
        ${this._renderDiscover("pihole", "pihole_host")}
        ${this._renderSecretField("App password", "pihole_api_key", !!s.pihole_api_key_set)}
        <label class="settings-row">
          <span>
            Verify TLS certificate
            <span class="muted" style="display:block;font-size:11.5px;"
              >On by default. Turn it off only for an instance that uses a self-signed certificate.</span
            >
          </span>
          <input
            type="checkbox"
            .checked=${s.pihole_verify_ssl}
            @change=${(e: Event) => this._update("pihole_verify_ssl", (e.target as HTMLInputElement).checked)}
          />
        </label>
        <label class="settings-row">
          <span>
            IoT network CIDR
            <span class="muted" style="display:block;font-size:11.5px;"
              >The subnet whose DNS your UniFi gateway forwards to Pi-hole, e.g.
              203.0.113.0/24. Used only to check whether it has a dedicated Pi-hole
              client group — never to configure DNS itself.</span
            >
          </span>
          <input
            type="text"
            placeholder="e.g. 203.0.113.0/24"
            .value=${s.pihole_iot_cidr ?? ""}
            @change=${(e: Event) => {
              const v = (e.target as HTMLInputElement).value.trim();
              this._update("pihole_iot_cidr", v ? v : null);
            }}
          />
        </label>
      </details>

      <details class="card" ?open=${this._isOpen("technitium")} @toggle=${(e: Event) => this._onToggle("technitium", e)}>
        <summary class="card-summary"><h3>Technitium DNS Server</h3>${this._statusPill(s, "technitium")}</summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Connects directly to a Technitium DNS Server instance over your LAN with an
          <strong>API token</strong> (Technitium → Administration → Sessions → Create token) to
          populate the <strong>Network Security</strong> tab's DNS section — blocking
          status, query totals, and the zone/record inventory. Read-only; nothing is ever
          toggled or edited on Technitium. Independent of Pi-hole above — configure either,
          both, or neither.
        </p>
        ${this._renderTestConnection("technitium")}
        <label class="settings-row">
          <span>Technitium host or IP</span>
          <input
            type="text"
            placeholder="e.g. dns.local or 192.168.1.6"
            .value=${s.technitium_host ?? ""}
            @change=${(e: Event) => {
              const v = (e.target as HTMLInputElement).value.trim();
              this._update("technitium_host", v ? v : null);
            }}
          />
        </label>
        ${this._renderDiscover("technitium", "technitium_host")}
        ${this._renderSecretField("API token", "technitium_api_token", !!s.technitium_api_token_set)}
        <label class="settings-row">
          <span>
            Verify TLS certificate
            <span class="muted" style="display:block;font-size:11.5px;"
              >On by default. Turn it off only for an instance that uses a self-signed certificate.</span
            >
          </span>
          <input
            type="checkbox"
            .checked=${s.technitium_verify_ssl}
            @change=${(e: Event) =>
              this._update("technitium_verify_ssl", (e.target as HTMLInputElement).checked)}
          />
        </label>
      </details>

      <details class="card" ?open=${this._isOpen("integration-security-scanner")} @toggle=${(e: Event) => this._onToggle("integration-security-scanner", e)}>
        <summary class="card-summary"><h3>Integration Security Scanner</h3></summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Static analysis of every installed integration's source, run on the weekly
          sweep below or on demand from the Scanner tab.
        </p>
        <label class="settings-row">
          <span>Run the weekly scan automatically</span>
          <input
            type="checkbox"
            .checked=${s.scanner_enabled}
            @change=${(e: Event) => this._update("scanner_enabled", (e.target as HTMLInputElement).checked)}
          />
        </label>
        <label class="settings-row">
          <span>
            Include network-reachability checks
            <span class="muted" style="display:block;font-size:11.5px;"
              >Best-effort connectivity probes against configured device hosts — off by
              default since it makes outbound requests.</span
            >
          </span>
          <input
            type="checkbox"
            .checked=${s.scanner_network_checks_enabled}
            @change=${(e: Event) =>
              this._update("scanner_network_checks_enabled", (e.target as HTMLInputElement).checked)}
          />
        </label>
      </details>

      <details class="card" ?open=${this._isOpen("unused-installs")} @toggle=${(e: Event) => this._onToggle("unused-installs", e)}>
        <summary class="card-summary"><h3>Unused Installs</h3></summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Informational hygiene checks for code that is present but that nothing uses:
          custom integrations with no config entry, entries with no entities, HACS
          downloads that never load, and dashboard resources no dashboard references.
        </p>
        <label class="settings-row">
          <span>
            Scan YAML-mode dashboard files
            <span class="muted" style="display:block;font-size:11.5px;"
              >Reads each YAML dashboard through Home Assistant's own loader so cards in
              included files count as used. Only card types are read; nothing is written.
              Off by default because it reads files from the configuration directory. With
              it off, the unused-resource check cannot evaluate while any YAML dashboard
              exists.</span
            >
          </span>
          <input
            type="checkbox"
            .checked=${s.hygiene_scan_yaml_dashboards}
            @change=${(e: Event) =>
              this._update("hygiene_scan_yaml_dashboards", (e.target as HTMLInputElement).checked)}
          />
        </label>
      </details>

      <details class="card" ?open=${this._isOpen("dashboard-files")} @toggle=${(e: Event) => this._onToggle("dashboard-files", e)}>
        <summary class="card-summary"><h3>Dashboard Files</h3></summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Lets administrators edit the YAML files under the configuration directory's
          <code>dashboards</code> folder from the Assets workspace. No other directory is
          reachable, files can only be modified (never created, renamed, or deleted), and
          every write is backed up and audited with the reason the operator gave.
        </p>
        <label class="settings-row">
          <span>
            Allow editing dashboard YAML files
            <span class="muted" style="display:block;font-size:11.5px;"
              >Off by default. While it is off the panel shows nothing and the server
              refuses every read and write, whichever access level is set. While it is on,
              who may edit still follows the SOC access level: owner only, or owner and
              administrators.</span
            >
          </span>
          <input
            type="checkbox"
            .checked=${s.dashboard_edit_enabled}
            @change=${(e: Event) =>
              this._update("dashboard_edit_enabled", (e.target as HTMLInputElement).checked)}
          />
        </label>
      </details>

      <details class="card" ?open=${this._isOpen("device-ssh")} @toggle=${(e: Event) => this._onToggle("device-ssh", e)}>
        <summary class="card-summary"><h3>Device SSH Collection</h3></summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Lets HA SOC open read-only SSH sessions to UniFi devices using a keypair the
          controller distributes to every adopted device. Commands come from a fixed
          allowlist in the integration; nothing configures or restarts a device. Used for
          the facts the UniFi API does not expose at any endpoint, such as per-port VLAN
          handling and the inform URL a device actually holds.
        </p>
        <label class="settings-row">
          <span>
            Allow read-only SSH to devices
            <span class="muted" style="display:block;font-size:11.5px;"
              >Off by default. While it is off the server refuses every run. Generate the
              keypair and paste the public key into the controller under Device
              Authentication, SSH Keys, then wait for the devices to re-provision.</span
            >
          </span>
          <input
            type="checkbox"
            .checked=${s.ssh_collection_enabled}
            @change=${(e: Event) =>
              this._update("ssh_collection_enabled", (e.target as HTMLInputElement).checked)}
          />
        </label>
        <label class="settings-row">
          <span>
            Device SSH username
            <span class="muted" style="display:block;font-size:11.5px;"
              >The site-wide account set in the controller's Device Authentication panel.</span
            >
          </span>
          <input
            type="text"
            .value=${s.ssh_username || ""}
            @change=${(e: Event) =>
              this._update("ssh_username", (e.target as HTMLInputElement).value || null)}
          />
        </label>
      </details>

      <details class="card" ?open=${this._isOpen("audit-log")} @toggle=${(e: Event) => this._onToggle("audit-log", e)}>
        <summary class="card-summary"><h3>Audit Log</h3></summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          <span class="tag enforced">enforced</span> Hash-chained JSONL, rotated on
          whichever of these two limits is hit first — see the Audit Log tab's
          <code>Verify chain</code> action.
        </p>
        <label class="settings-row">
          <span>Retention (days)</span>
          <input
            type="number"
            min="7"
            max="3650"
            .value=${String(s.audit_retention_days)}
            @change=${(e: Event) =>
              this._update("audit_retention_days", Number((e.target as HTMLInputElement).value))}
          />
        </label>
        <label class="settings-row">
          <span>Maximum size (MB)</span>
          <input
            type="number"
            min="1"
            .value=${String(Math.round(s.audit_max_bytes / MB))}
            @change=${(e: Event) =>
              this._update("audit_max_bytes", Math.round(Number((e.target as HTMLInputElement).value) * MB))}
          />
        </label>
      </details>

      <details class="card" ?open=${this._isOpen("siem-syslog")} @toggle=${(e: Event) => this._onToggle("siem-syslog", e)}>
        <summary class="card-summary"><h3>SIEM / Syslog Export</h3></summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Exports finalized hash-chained audit records as RFC 5424 with JSON or
          CEF 0, or as bare canonical JSON for collectors that explicitly require
          it. TCP and TLS retain RFC 6587 octet framing. This stays disabled until
          a destination is configured.
        </p>
        <label class="settings-row">
          <span>
            Payload format
            <span class="muted" style="display:block;font-size:11.5px;"
              >Independent of the UDP, TCP, or TLS transport below.</span
            >
          </span>
          <select
            .value=${s.syslog_format}
            @change=${(e: Event) =>
              this._update(
                "syslog_format",
                (e.target as HTMLSelectElement).value as HaSocSettings["syslog_format"]
              )}
          >
            <option value="rfc5424_json">RFC 5424 + Raw audit JSON (default)</option>
            <option value="cef">RFC 5424 + CEF 0</option>
            <option value="raw_json">Bare Raw JSON (collector compatibility)</option>
          </select>
        </label>
        ${s.syslog_format === "raw_json"
          ? html`<p class="muted" style="font-size:12px;color:var(--warning-color,#ffa600);">
              Bare Raw JSON has no RFC 5424 envelope. Use it only when the receiver
              explicitly requires JSON-only input; RFC 5424 + JSON remains the
              standards-based default.
            </p>`
          : ""}
        <label class="settings-row">
          <span>Transport</span>
          <select
            .value=${s.syslog_transport}
            @change=${(e: Event) =>
              this._update(
                "syslog_transport",
                (e.target as HTMLSelectElement).value as HaSocSettings["syslog_transport"]
              )}
          >
            <option value="disabled">Disabled</option>
            <option value="udp">UDP (unencrypted fallback)</option>
            <option value="tcp">TCP (unencrypted fallback)</option>
            <option value="tls">TLS over TCP</option>
          </select>
        </label>
        ${s.syslog_transport === "udp" || s.syslog_transport === "tcp"
          ? html`<p class="muted" style="font-size:12px;color:var(--warning-color,#ffa600);">
              UDP/TCP Syslog is unencrypted. Restrict it to a dedicated management
              VLAN or VPN path and migrate to TLS when certificates are assigned.
            </p>`
          : ""}
        <label class="settings-row">
          <span>SIEM host or IP</span>
          <input
            type="text"
            placeholder="e.g. sem.example.lan"
            .value=${s.syslog_host ?? ""}
            @change=${(e: Event) => {
              const v = (e.target as HTMLInputElement).value.trim();
              this._update("syslog_host", v ? v : null);
            }}
          />
        </label>
        <label class="settings-row">
          <span>Port <span class="muted" style="display:block;font-size:11.5px;">Common: 514 UDP/TCP, 6514 TLS</span></span>
          <input
            type="number"
            min="1"
            max="65535"
            .value=${String(s.syslog_port)}
            @change=${(e: Event) => this._update("syslog_port", Number((e.target as HTMLInputElement).value))}
          />
        </label>
        <label class="settings-row">
          <span>Facility</span>
          <select
            .value=${String(s.syslog_facility)}
            @change=${(e: Event) => this._update("syslog_facility", Number((e.target as HTMLSelectElement).value))}
          >
            ${Array.from({ length: 8 }, (_, i) => html`<option value=${String(16 + i)}>local${i}</option>`)}
          </select>
        </label>
        ${s.syslog_transport === "tls"
          ? html`<label class="settings-row">
              <span>
                Verify SIEM TLS certificate
                <span class="muted" style="display:block;font-size:11.5px;"
                  >On by default. Turn off only while the receiver uses a self-signed
                  certificate, then re-enable after certificate assignment.</span
                >
              </span>
              <input
                type="checkbox"
                .checked=${s.syslog_tls_verify}
                @change=${(e: Event) =>
                  this._update("syslog_tls_verify", (e.target as HTMLInputElement).checked)}
              />
            </label>`
          : ""}
        ${s.syslog_status
          ? html`<p class="muted" style="font-size:12px;">
              Status: ${s.syslog_status.last_error
                ? `error — ${s.syslog_status.last_error}`
                : s.syslog_status.connected
                  ? "connected"
                  : s.syslog_status.enabled
                    ? "waiting for first delivery"
                    : "disabled"}.
              Sent ${s.syslog_status.sent}; queued ${s.syslog_status.queued}; dropped
              ${s.syslog_status.dropped}. Format ${s.syslog_status.format}.
            </p>`
          : ""}

        <div class="syslog-subsection-divider" role="separator"></div>
        <h4 class="syslog-subsection-heading">Syslog Receiver (opposite direction)</h4>
        <p class="muted" style="margin-top:-4px;font-size:12.5px;">
          Receives forwarded logs over UDP instead of sending HA SOC's own audit
          records out — compatible with the "logspout" HA add-on, which forwards
          every Docker container's stdout/stderr on this host. UDP only this
          phase; TCP/TLS receive is a documented follow-up. Point logspout's
          <code>syslog+udp://</code> target at this host and the port below.
        </p>
        <label class="settings-row">
          <span>Enable syslog receiver</span>
          <input
            type="checkbox"
            .checked=${s.syslog_receiver_enabled}
            @change=${(e: Event) =>
              this._update("syslog_receiver_enabled", (e.target as HTMLInputElement).checked)}
          />
        </label>
        <label class="settings-row">
          <span
            >Listen port
            <span class="muted" style="display:block;font-size:11.5px;"
              >Distinct from the exporter's port above and from SNMP's; the HA SOC
              Probe add-on binds this port (host networking).</span
            ></span
          >
          <input
            type="number"
            min="1"
            max="65535"
            .value=${String(s.syslog_receiver_port)}
            @change=${(e: Event) =>
              this._update("syslog_receiver_port", Number((e.target as HTMLInputElement).value))}
          />
        </label>
        ${s.syslog_receiver_status
          ? html`<p class="muted" style="font-size:12px;">
              Status: ${s.syslog_receiver_status.error
                ? `error — ${s.syslog_receiver_status.error}`
                : s.syslog_receiver_status.running
                  ? "listening"
                  : s.syslog_receiver_status.enabled
                    ? "starting"
                    : "disabled"}.
              ${s.syslog_receiver_status.entry_count != null
                ? html`Buffered ${s.syslog_receiver_status.entry_count} entries.`
                : ""}
              ${s.syslog_receiver_status.last_received_at
                ? html`Last received ${s.syslog_receiver_status.last_received_at}.`
                : ""}
            </p>`
          : ""}
      </details>

      <details class="card" ?open=${this._isOpen("security-integrations-health")} @toggle=${(e: Event) => this._onToggle("security-integrations-health", e)}>
        <summary class="card-summary"><h3>Security Integrations Health</h3></summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          What shows up in the always-present Dashboard security card. A source stays on
          by default — a device or integration you haven't installed just reports "not
          installed" rather than being hidden, and turning a toggle off here only affects
          this dashboard section, nothing else.
        </p>
        ${ENTITY_DOMAIN_SOURCE_LABELS.map(
          ({ domain, label }) => html`
            <label class="settings-row">
              <span>${label}</span>
              <input
                type="checkbox"
                .checked=${s.security_sources_enabled?.[domain] ?? true}
                @change=${(e: Event) =>
                  this._updateSecuritySource(domain, (e.target as HTMLInputElement).checked)}
              />
            </label>
          `
        )}
        <h4 style="margin:16px 0 4px;font-size:12px;text-transform:uppercase;letter-spacing:0.03em;color:var(--secondary-text-color);">
          Integrations Loaded
        </h4>
        ${NAMED_INTEGRATION_SOURCE_LABELS.map(({ domain, label }) => this._renderIntegrationRow(domain, label))}
      </details>

      <details class="card" ?open=${this._isOpen("host-probe")} @toggle=${(e: Event) => this._onToggle("host-probe", e)}>
        <summary class="card-summary"><h3>Host Probe Add-on</h3></summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Real socket-level port visibility on the Home Assistant host needs the optional
          <strong>HA SOC Probe</strong> companion add-on — see the Scanner tab's Host
          Probe card for its current status, and the project README for install steps.
          The add-on's own scan interval is set from its add-on Configuration tab.
        </p>
      </details>

      <details class="card" ?open=${this._isOpen("snmpv3")} @toggle=${(e: Event) => this._onToggle("snmpv3", e)}>
        <summary class="card-summary"><h3>SNMPv3 Telemetry</h3>${this._statusPill(s, "snmpv3")}</summary>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Optional read-only Net-SNMP service in the HA SOC Probe for monitoring and
          observability tools. Only SNMPv3 USM <strong>AuthPriv</strong> is supported,
          using SHA-256 authentication and AES-128 privacy. SNMPv1/v2c, write access,
          and wildcard listeners are not available.
        </p>
        <label class="settings-row">
          <span>
            Listener IP
            <span class="muted" style="display:block;font-size:11.5px;"
              >An exact Home Assistant address, such as 192.0.2.3; never 0.0.0.0, and not an
              IPv6 link-local (fe80::) address.</span
            >
          </span>
          <input
            type="text"
            placeholder="e.g. 192.0.2.3"
            .value=${this._snmpValue("snmp_listen_address") ?? ""}
            @input=${(e: Event) => {
              const v = (e.target as HTMLInputElement).value.trim();
              this._stageSnmp("snmp_listen_address", v ? v : null);
            }}
          />
        </label>
        <label class="settings-row">
          <span>Port</span>
          <input
            type="number"
            min="1"
            max="65535"
            .value=${String(this._snmpValue("snmp_port") ?? "")}
            @input=${(e: Event) => {
              const v = (e.target as HTMLInputElement).value;
              this._stageSnmp("snmp_port", v === "" ? undefined : Number(v));
            }}
          />
        </label>
        <label class="settings-row">
          <span>Security name</span>
          <input
            type="text"
            placeholder="e.g. solarwinds_sem"
            .value=${this._snmpValue("snmp_username") ?? ""}
            @input=${(e: Event) => {
              const v = (e.target as HTMLInputElement).value.trim();
              this._stageSnmp("snmp_username", v ? v : null);
            }}
          />
        </label>
        ${this._renderSnmpSecretField(
          "Authentication passphrase (20+ characters)",
          "snmp_auth_passphrase",
          !!s.snmp_auth_passphrase_set
        )}
        ${this._renderSnmpSecretField(
          "Privacy passphrase (20+ characters, different)",
          "snmp_priv_passphrase",
          !!s.snmp_priv_passphrase_set
        )}
        <p class="muted" style="font-size:11.5px;">
          Accepted credential characters: letters, numbers, and
          <code>._~!@$%^&amp;*+=:,-</code>. Restrict UDP/161 to your management or
          monitoring VLAN at the network firewall.
        </p>
        <label class="settings-row">
          <span>
            Enable SNMPv3
            <span class="muted" style="display:block;font-size:11.5px;"
              >The Probe must be installed and running. Complete every field above first.</span
            >
          </span>
          <input
            type="checkbox"
            .checked=${!!this._snmpValue("snmp_enabled")}
            @change=${(e: Event) =>
              this._stageSnmp("snmp_enabled", (e.target as HTMLInputElement).checked)}
          />
        </label>
        ${this._renderSnmpApply()}
        ${this._renderSnmpStatus(s)}
      </details>
      </div>
    `;
  }
}
