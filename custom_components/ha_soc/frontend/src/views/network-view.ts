import { html, css, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import { sharedStyles } from "../styles";
import { HaSocCustomizableView } from "../customizable-view";
import type { LayoutSection } from "../customize";
import { navigate, navigateToHaPath, devicesForIntegrationPath } from "../nav";
import { SortState, sortRows, sortableTh } from "../sortable";
import {
  NetworkOverview,
  NetworkClientRow,
  WifiSsidReadiness,
  WifiFinding,
  NetworkDeviceRow,
  ProtectCamera,
  ProtectEvent,
  UniFiBandwidth,
  UniFiThreatRow,
  UniFiHistorySummary,
  UniFiClientEvent,
  UniFiThreatSeverity,
  ContainmentPlan,
  ContainmentPreset,
  fetchNetworkOverview,
  fetchUniFiHistorySummary,
  fetchUniFiThreats,
  fetchUniFiClientHistory,
  planContainment,
  applyContainment,
} from "../data/ha-soc-ws";

const CONTAINMENT_PRESETS: { value: ContainmentPreset; label: string; help: string }[] = [
  {
    value: "no_internet",
    label: "No internet",
    help: "Blocks new connections to the internet. Local devices and replies to connections others open still work.",
  },
  {
    value: "internet_only",
    label: "Internet only",
    help: "Blocks the rest of its zone across VLANs; the internet still works. Same-VLAN neighbours stay reachable.",
  },
  {
    value: "quarantine",
    label: "Quarantine",
    help: "Blocks the internet and its zone in every state, plus a switch ACL rule for its own network. Only the gateway (DHCP, DNS) stays reachable.",
  },
  { value: "lan_only", label: "LAN only", help: "Another name for No internet." },
];

const CONTAINMENT_ROLE_TEXT: Record<string, string> = {
  allow_dns: "Allow DNS to the zone's resolvers",
  block_internet: "Block to the internet (External zone)",
  block_zone: "Block to the rest of its own zone",
  block_l2: "Switch ACL rule: block its frames on its network",
};

const PAGE_SIZE_OPTIONS: (number | "all")[] = [25, 50, 100, "all"];

// Scheme gate for every external href: only http(s) reaches an anchor; anything else returns null and renders as text.
function safeExternalHref(href: string | null): string | null {
  if (!href) return null;
  try {
    const scheme = new URL(href).protocol;
    return scheme === "http:" || scheme === "https:" ? href : null;
  } catch {
    // Not an absolute URL: refuse it rather than let the browser resolve it.
    return null;
  }
}

@customElement("ha-soc-network-view")
export class HaSocNetworkView extends HaSocCustomizableView {
  protected get viewId() {
    return "network";
  }
  static styles = [
    sharedStyles,
    css`
      .wifi-ssid {
        border: 1px solid var(--divider-color, #e0e0e0);
        border-radius: 8px;
        padding: 10px 12px;
        margin-bottom: 10px;
      }
      .wifi-head {
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
        margin-bottom: 6px;
      }
      .wifi-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
        gap: 4px 16px;
        font-size: 13px;
      }
      .wifi-grid .muted {
        display: block;
        font-size: 11px;
        text-transform: uppercase;
        letter-spacing: 0.04em;
      }
      .wifi-filter {
        display: flex;
        align-items: center;
        gap: 8px;
        margin-bottom: 10px;
      }
      ul.findings {
        margin: 8px 0 0;
        padding: 0;
        list-style: none;
      }
      .finding {
        display: flex;
        gap: 8px;
        align-items: baseline;
        font-size: 13px;
        padding: 3px 0;
      }
      .finding .sev {
        flex: 0 0 auto;
        font-size: 10px;
        text-transform: uppercase;
        letter-spacing: 0.05em;
        border-radius: 4px;
        padding: 1px 6px;
        background: var(--secondary-background-color, #f0f0f0);
      }
      .finding.blocking .sev {
        background: var(--error-color, #db4437);
        color: #fff;
      }
      .finding.possible .sev {
        background: var(--warning-color, #ffa600);
        color: #000;
      }
      .stat-row {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
        gap: 12px;
        margin-bottom: 16px;
      }
      .stat-tile {
        background: var(--card-background-color, #fff);
        border-radius: var(--ha-card-border-radius, 12px);
        box-shadow: var(--ha-card-box-shadow, 0 1px 2px rgba(0, 0, 0, 0.08));
        padding: 14px 16px;
        display: flex;
        flex-direction: column;
        gap: 6px;
      }
      .stat-tile .label {
        font-size: 11px;
        font-weight: 600;
        text-transform: uppercase;
        letter-spacing: 0.03em;
        color: var(--secondary-text-color);
      }
      .stat-tile .value {
        font-size: 26px;
        font-weight: 700;
        line-height: 1.1;
      }
      .stat-tile .sub {
        font-size: 12px;
        color: var(--secondary-text-color);
      }
      .dot {
        display: inline-block;
        width: 10px;
        height: 10px;
        border-radius: 50%;
        margin-right: 6px;
        vertical-align: middle;
      }
      .dot.good {
        background: var(--status-good);
      }
      .dot.bad {
        background: var(--status-critical);
      }
      .dot.unknown {
        background: var(--cat-other);
      }
      .ssid-list {
        display: flex;
        flex-direction: column;
        gap: 8px;
      }
      .ssid-row {
        display: flex;
        align-items: center;
        gap: 10px;
        font-size: 13px;
      }
      .ssid-row .name {
        min-width: 140px;
        font-weight: 600;
      }
      .ssid-row .bar {
        flex: 1;
        height: 8px;
        border-radius: 4px;
        background: rgba(var(--rgb-primary-text-color, 0, 0, 0), 0.06);
        overflow: hidden;
      }
      .ssid-row .bar > span {
        display: block;
        height: 100%;
        background: var(--primary-color);
      }
      .ssid-row .count {
        min-width: 32px;
        text-align: right;
        font-variant-numeric: tabular-nums;
        font-weight: 700;
      }
      .ssid-row.clickable {
        cursor: pointer;
        border-radius: 6px;
        padding: 4px 6px;
        margin: -4px -6px;
      }
      .ssid-row.clickable:hover {
        background: rgba(var(--rgb-primary-text-color, 0, 0, 0), 0.04);
      }
      .ssid-row.active {
        background: rgba(var(--rgb-primary-color, 3, 155, 229), 0.12);
      }
      .ssid-row.active .name {
        color: var(--primary-color);
      }
      .filters {
        display: flex;
        gap: 8px;
        align-items: center;
        flex-wrap: wrap;
        margin-bottom: 10px;
      }
      .filters label {
        font-size: 12px;
        color: var(--secondary-text-color);
        display: inline-flex;
        align-items: center;
        gap: 6px;
      }
      .active-filter {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        font-size: 12px;
        background: var(--primary-color);
        color: #fff;
        padding: 4px 10px;
        border-radius: 100px;
        cursor: pointer;
      }
      .thumb-link {
        color: var(--primary-color);
        cursor: pointer;
        text-decoration: none;
      }
      .plate {
        font-family: var(--ha-font-family-code, monospace);
        font-weight: 700;
        letter-spacing: 0.06em;
        background: rgba(var(--rgb-primary-text-color, 0, 0, 0), 0.06);
        padding: 2px 6px;
        border-radius: 4px;
      }
      .table-wrap {
        overflow-x: auto;
      }
      .toolbar input {
        flex: 1;
        min-width: 180px;
      }
      td.num,
      th.num {
        text-align: right;
        font-variant-numeric: tabular-nums;
      }
      .mono {
        font-family: var(--ha-font-family-code, monospace);
        font-size: 12px;
      }
      .match {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        font-size: 11px;
        font-weight: 600;
        padding: 3px 8px;
        border-radius: 100px;
        cursor: pointer;
      }
      .match.failing {
        background: rgba(var(--rgb-error-color, 219, 68, 55), 0.15);
        color: var(--error-color, #db4437);
      }
      .match.healthy {
        background: rgba(67, 160, 71, 0.15);
        color: var(--success-color, #43a047);
      }
      .match.other {
        background: rgba(var(--rgb-primary-text-color, 0, 0, 0), 0.06);
        color: var(--secondary-text-color);
      }
      .alert {
        background: rgba(var(--rgb-error-color, 219, 68, 55), 0.1);
        border: 1px solid var(--error-color, #db4437);
        border-radius: 10px;
        padding: 12px 16px;
        margin-bottom: 16px;
        font-size: 13.5px;
        color: var(--primary-text-color);
        line-height: 1.5;
      }
      .footer {
        display: flex;
        align-items: center;
        gap: 8px;
        margin-top: 10px;
        font-size: 12.5px;
        color: var(--secondary-text-color);
      }
      .footer select {
        margin-left: auto;
      }
      .note {
        font-size: 11.5px;
        color: var(--secondary-text-color);
        margin-top: 8px;
        line-height: 1.5;
      }
    `,
  ];

  // One-shot Clients search pre-fill from nav.ts; the panel clears it after updated() consumes it.
  @property({ attribute: false }) initialClientFilter: string | null = null;

  @state() private _overview: NetworkOverview | null = null;
  @state() private _loading = true;
  @state() private _error: string | null = null;

  @state() private _clientSearch = "";
  @state() private _clientPage = 0;
  @state() private _clientPageSize: number | "all" = 25;
  @state() private _clientVlanFilter = "";
  @state() private _clientSsidFilter = "";
  @state() private _clientSort: SortState | null = null;
  // null means "not yet chosen": the view opens on the IoT SSID when it can
  // find one. Choosing "All SSIDs" sets "", which is a choice and sticks.
  @state() private _wifiSsidFilter: string | null = null;
  @state() private _deviceSearch = "";
  @state() private _devicePage = 0;
  @state() private _devicePageSize: number | "all" = 25;
  @state() private _deviceSort: SortState | null = null;
  @state() private _protectSort: SortState | null = null;
  @state() private _eventSort: SortState | null = null;

  // UniFi monitor history. Loaded beside the overview; a failure here never
  // hides the rest of the tab.
  @state() private _historySummary: UniFiHistorySummary | null = null;
  @state() private _threats: UniFiThreatRow[] = [];
  @state() private _historyError: string | null = null;
  @state() private _threatSeverity: UniFiThreatSeverity | "" = "";
  @state() private _threatAction: "alert" | "block" | "" = "";
  @state() private _threatAddress = "";
  @state() private _threatShowIgnored = false;
  @state() private _clientHistory: { row: NetworkClientRow; events: UniFiClientEvent[] | null; error: string | null } | null =
    null;
  // Containment: the dialog for one client, its dry-run plan, and the outcome.
  @state() private _containFor: NetworkClientRow | null = null;
  @state() private _containPreset: ContainmentPreset = "no_internet";
  @state() private _containPlan: ContainmentPlan | null = null;
  @state() private _containBusy = false;
  @state() private _containError: string | null = null;
  @state() private _containDone: string | null = null;

  connectedCallback(): void {
    super.connectedCallback();
    this._load();
  }

  updated(changed: Map<string, unknown>): void {
    super.updated(changed);
    if (changed.has("initialClientFilter") && this.initialClientFilter) {
      this._clientSearch = this.initialClientFilter;
      this._clientPage = 0;
      this.dispatchEvent(new CustomEvent("client-filter-consumed"));
    }
  }

  private async _load() {
    this._loading = true;
    this._error = null;
    void this._loadHistory();
    try {
      this._overview = await fetchNetworkOverview(this.hass);
    } catch (e) {
      this._error = e instanceof Error ? e.message : String(e);
      this._overview = null;
    } finally {
      this._loading = false;
    }
  }

  private async _loadHistory() {
    try {
      const [summary, threats] = await Promise.all([
        fetchUniFiHistorySummary(this.hass),
        fetchUniFiThreats(this.hass, {
          severity: this._threatSeverity || undefined,
          action: this._threatAction || undefined,
          address: this._threatAddress.trim() || undefined,
          include_ignored: this._threatShowIgnored,
          limit: 200,
        }),
      ]);
      this._historySummary = summary;
      this._threats = threats.threats;
      this._historyError = null;
    } catch (e) {
      this._historyError = e instanceof Error ? e.message : String(e);
    }
  }

  private async _openClientHistory(row: NetworkClientRow) {
    if (!row.mac) return;
    this._clientHistory = { row, events: null, error: null };
    try {
      const result = await fetchUniFiClientHistory(this.hass, row.mac);
      if (this._clientHistory?.row === row) this._clientHistory = { row, events: result.events, error: null };
    } catch (e) {
      if (this._clientHistory?.row === row)
        this._clientHistory = { row, events: null, error: e instanceof Error ? e.message : String(e) };
    }
  }

  private _openContain(row: NetworkClientRow) {
    this._containFor = row;
    this._containPreset = "no_internet";
    this._containPlan = null;
    this._containError = null;
    this._containDone = null;
  }

  private async _previewContain() {
    const row = this._containFor;
    if (!row?.mac) return;
    this._containBusy = true;
    this._containError = null;
    this._containPlan = null;
    try {
      this._containPlan = await planContainment(this.hass, row.mac, this._containPreset);
    } catch (e) {
      this._containError = e instanceof Error ? e.message : String(e);
    } finally {
      this._containBusy = false;
    }
  }

  private async _applyContain() {
    const plan = this._containPlan;
    if (!plan) return;
    const name = plan.client.name || plan.mac;
    const count = plan.policies.length;
    const acl = plan.acl_rules.length;
    const ok = window.confirm(
      `Contain ${name} (${plan.mac}, ${plan.client.ip}) with "${plan.preset}"?\n\n` +
        `This creates ${count} firewall ${count === 1 ? "policy" : "policies"}` +
        (acl ? ` and ${acl} switch ACL ${acl === 1 ? "rule" : "rules"}` : "") +
        ` on the gateway and moves them to the front of their zone pair's order. ` +
        `HA SOC plans again from a fresh read before writing and rolls back if any step fails. ` +
        `A reorder made in the UniFi UI at the same moment is overwritten.\n\n` +
        `Undo: Network Security, Active containments, Release. ${plan.undo}`
    );
    if (!ok) return;
    this._containBusy = true;
    this._containError = null;
    try {
      const result = await applyContainment(this.hass, plan.mac, plan.preset);
      this._containDone =
        `Contained ${name}: ${result.policies.length} ${result.policies.length === 1 ? "policy" : "policies"}` +
        (result.acl_rules.length ? ` and ${result.acl_rules.length} ACL rule(s)` : "") +
        " created. Release it from Network Security, Active containments.";
      this._containPlan = null;
    } catch (e) {
      this._containError = e instanceof Error ? e.message : String(e);
    } finally {
      this._containBusy = false;
    }
  }

  private _fmtBytes(n: number | null | undefined): string {
    if (n == null) return "—";
    if (n < 1024) return `${n} B`;
    const units = ["KB", "MB", "GB", "TB", "PB"];
    let v = n / 1024;
    let i = 0;
    while (v >= 1024 && i < units.length - 1) {
      v /= 1024;
      i++;
    }
    return `${v.toFixed(v >= 100 ? 0 : 1)} ${units[i]}`;
  }

  private _fmtRate(bps: number | null | undefined): string {
    if (bps == null) return "—";
    const bits = bps * 8;
    if (bits < 1000) return `${bits} bps`;
    const units = ["kbps", "Mbps", "Gbps"];
    let v = bits / 1000;
    let i = 0;
    while (v >= 1000 && i < units.length - 1) {
      v /= 1000;
      i++;
    }
    return `${v.toFixed(v >= 100 ? 0 : 1)} ${units[i]}`;
  }

  private _fmtBandwidth(b: UniFiBandwidth | null): string {
    if (!b) return "—";
    return `↓ ${this._fmtBytes(b.rx_bytes)} · ↑ ${this._fmtBytes(b.tx_bytes)}`;
  }

  private _fmtUptime(seconds: number | null): string {
    if (seconds == null) return "—";
    const d = Math.floor(seconds / 86400);
    const h = Math.floor((seconds % 86400) / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    if (d > 0) return `${d}d ${h}h`;
    if (h > 0) return `${h}h ${m}m`;
    return `${m}m`;
  }

  private _fmtLastSeen(epoch: number | null): string {
    if (epoch == null) return "—";
    const now = Date.now() / 1000;
    const diff = Math.max(0, now - epoch);
    if (diff < 60) return "just now";
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    if (diff < 86400 * 30) return `${Math.floor(diff / 86400)}d ago`;
    return new Date(epoch * 1000).toLocaleDateString();
  }

  private _fmtVlan(v: number | string | null): string {
    if (v == null || v === "") return "—";
    return String(v);
  }

  private _renderMatch(row: NetworkClientRow) {
    const m = row.integration_match;
    if (!m) return html`<span class="muted">—</span>`;
    const cls = m.failing ? "failing" : m.healthy ? "healthy" : "other";
    const icon = m.failing ? "⚠" : m.healthy ? "●" : "○";
    const title = `${m.domain} — config entry state: ${m.state}. Click to open in Home Assistant.`;
    return html`
      <span
        class="match ${cls}"
        title=${title}
        @click=${() => navigateToHaPath(devicesForIntegrationPath(m.entry_id))}
      >
        ${icon} ${m.domain}${m.failing ? " failing" : ""}
      </span>
    `;
  }

  private _filter<T extends NetworkClientRow>(rows: T[], q: string): T[] {
    const s = q.trim().toLowerCase();
    if (!s) return rows;
    return rows.filter((r) =>
      [r.name, r.ipv4, r.ipv6, r.mac, r.ssid, r.integration_match?.domain]
        .filter(Boolean)
        .some((v) => String(v).toLowerCase().includes(s))
    );
  }

  private _paginate<T>(rows: T[], page: number, size: number | "all"): T[] {
    if (size === "all") return rows;
    return rows.slice(page * size, page * size + size);
  }

  // One notice for everything the snapshot could not deliver, so a capped table
  // or a second site is never mistaken for the whole picture.
  private _renderDataLimits(o: NetworkOverview) {
    const d = o.data_limits;
    if (!d) return nothing;
    const notes: string[] = [];
    if ((d.site_count ?? 1) > 1) {
      notes.push(
        `This console has ${d.site_count} sites; only ${d.site_name ?? "the first"} is shown.`
      );
    }
    if (d.clients_truncated) notes.push("The client list hit the fetch ceiling and is incomplete.");
    if (d.clients_partial_error) notes.push(`Clients: ${d.clients_partial_error}`);
    if (d.devices_truncated) notes.push("The device list hit the fetch ceiling and is incomplete.");
    if (d.devices_partial_error) notes.push(`Devices: ${d.devices_partial_error}`);
    if (d.device_details_skipped)
      notes.push(`${d.device_details_skipped} device(s) were listed without per-device detail.`);
    if (d.ssid_details_skipped)
      notes.push(`${d.ssid_details_skipped} SSID(s) were listed without per-SSID detail.`);
    if (!notes.length) return nothing;
    return html`<div class="alert" style="margin-bottom:8px;">${notes.map((n) => html`<div>${n}</div>`)}</div>`;
  }

  render() {
    if (this._loading) return html`<div class="empty">Loading network…</div>`;
    if (this._error)
      return html`<div class="alert">Could not load the Network overview: ${this._error}</div>`;
    const o = this._overview;
    if (!o) return html`<div class="empty">No network data.</div>`;

    if (!o.configured) {
      return html`
        <div class="card">
          <h3>UniFi Network not configured</h3>
          <p class="muted" style="font-size:13px;line-height:1.6;">
            Add a UniFi Network controller host and a local API key in
            <strong>Settings</strong> (owner only) to see status, WAN throughput,
            wireless clients, and the client / device tables here. The API key is a
            local one generated on the console under
            <em>Settings → Control Plane → Integrations</em>; nothing leaves your LAN.
          </p>
          <button class="ha-btn" @click=${() => navigate(this, "settings")}>
            Open Settings
          </button>
        </div>
        ${this._renderProtectCard(o)}
      `;
    }

    if (!o.reachable) {
      return html`
        <div class="alert">
          <strong>UniFi Network is configured but not reachable.</strong><br />
          ${o.error ?? "Unknown error."}
        </div>
        <button class="ha-btn" @click=${() => this._load()}>Retry</button>
        ${this._renderProtectCard(o)}
      `;
    }

    const sections: LayoutSection[] = [
      {
        id: "overview",
        title: "Status & Wireless Overview",
        hideable: false,
        render: () =>
          html`${this._renderFailingBanner(o)} ${this._renderDataLimits(o)} ${this._renderStats(o)} ${this._renderSsid(o)}`,
      },
      {
        id: "clients",
        title: "Clients",
        render: () => html`${this._renderContainDialog()} ${this._renderClientHistory()} ${this._renderClientsTable(o)}`,
      },
      { id: "threats", title: "Threats & Client History", render: () => this._renderThreats() },
      { id: "devices", title: "Network Devices", render: () => this._renderDevicesTable(o) },
      {
        id: "wifi-join",
        title: "Wi-Fi Join Diagnostics",
        render: () => this._renderWifiJoin(o),
      },
      { id: "protect", title: "UniFi Protect", render: () => this._renderProtectCard(o) },
    ];
    return html`
      ${this._renderSections(sections)}
      <div class="footer">
        <span>Last updated ${new Date(o.generated_at).toLocaleTimeString()}</span>
        <button class="ha-btn" style="margin-left:auto;" @click=${() => this._load()}>
          Refresh
        </button>
      </div>
    `;
  }

  private _renderFailingBanner(o: NetworkOverview) {
    if (!o.failing_endpoint_count) return nothing;
    return html`
      <div class="alert">
        <strong>⚠ ${o.failing_endpoint_count} Home Assistant integration${
          o.failing_endpoint_count === 1 ? "" : "s"
        } with a failing config entry ${
          o.failing_endpoint_count === 1 ? "is" : "are"
        } still present on the network.</strong>
        An integration whose device is online (a live client below) but whose config
        entry is in a setup-error/retry state is exactly the "an integration IP is
        failing" case — the device is reachable, so the fault is the integration, not
        the network. Look for the red <span class="match failing" style="cursor:default;"
        >⚠ failing</span> tags in the Integration column.
      </div>
    `;
  }

  private _renderStats(o: NetworkOverview) {
    const statusGood = o.status === "online";
    const inet = o.internet_connected;
    return html`
      <div class="stat-row">
        <div class="stat-tile">
          <div class="label">Network Status</div>
          <div class="value">
            <span class="dot ${statusGood ? "good" : "bad"}"></span>${
              statusGood ? "Online" : "Offline"
            }
          </div>
          <div class="sub">${o.site_id ? `site ${o.site_id}` : ""}</div>
        </div>
        <div class="stat-tile">
          <div class="label">Internet</div>
          <div class="value">
            <span class="dot ${inet === true ? "good" : inet === false ? "bad" : "unknown"}"></span>${
              inet === true ? "Connected" : inet === false ? "Down" : "Unknown"
            }
          </div>
          <div class="sub">${o.wan.ip ? `WAN ${o.wan.ip}` : o.wan.port ? o.wan.port : "—"}</div>
        </div>
        <div class="stat-tile">
          <div class="label">WAN Bandwidth</div>
          <div class="value" style="font-size:18px;">
            ↓ ${this._fmtRate(o.wan.rx_rate_bps)}
          </div>
          <div class="sub">↑ ${this._fmtRate(o.wan.tx_rate_bps)}${o.wan.port ? ` · ${o.wan.port}` : ""}</div>
        </div>
        <div class="stat-tile">
          <div class="label">Wireless Clients</div>
          <div class="value">${o.wireless_client_count}</div>
          <div class="sub">${o.wired_client_count} wired</div>
        </div>
        <div class="stat-tile">
          <div class="label">Total Clients</div>
          <div class="value">${o.total_client_count}</div>
          <div class="sub">${o.devices.length} network devices</div>
        </div>
      </div>
    `;
  }

  // Clicking an SSID toggles the Clients table's SSID filter and jumps to the table.
  private _selectSsid(ssid: string) {
    this._clientSsidFilter = this._clientSsidFilter === ssid ? "" : ssid;
    this._clientPage = 0;
    if (this._clientSsidFilter) {
      this.updateComplete.then(() => {
        this.renderRoot?.querySelector("#clients-card")?.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    }
  }

  private _renderFinding(f: WifiFinding) {
    return html`
      <li class="finding ${f.severity}">
        <span class="sev">${f.severity}</span>
        <span>${f.message}</span>
      </li>
    `;
  }

  private _apScopeText(s: WifiSsidReadiness): string {
    const scope = s.ap_scope;
    if (scope.type === "ALL") return "Every access point";
    if (scope.type === "DEVICE_TAGS") return `${scope.tag_count} device tags (not resolvable)`;
    const named = scope.device_names.join(", ");
    const unresolved = scope.unresolved ? ` + ${scope.unresolved} unlisted` : "";
    return named ? `${named}${unresolved}` : `${scope.unresolved} unlisted access points`;
  }

  private _renderSsidReadiness(o: NetworkOverview, s: WifiSsidReadiness) {
    // Which APs actually carry the SSID right now, as against which are permitted to.
    const carrying = new Set(
      o.clients.filter((c) => !c.wired && c.ssid === s.ssid && c.ap).map((c) => c.ap as string)
    );
    const bands = s.frequencies.length ? s.frequencies.map((f) => `${f} GHz`).join(", ") : "—";
    return html`
      <div class="wifi-ssid">
        <div class="wifi-head">
          <strong>${s.ssid}</strong>
          <span class="pill ${s.enabled === false ? "bad" : "ok"}">
            ${s.enabled === false ? "disabled" : "enabled"}
          </span>
          ${s.kind === "IOT_OPTIMIZED" ? html`<span class="pill">IoT optimised</span>` : nothing}
          ${s.security ? html`<span class="pill">${s.security}</span>` : nothing}
        </div>
        <div class="wifi-grid">
          <div><span class="muted">Network</span> ${s.network ?? "—"}</div>
          <div><span class="muted">Radios</span> ${bands}</div>
          <div><span class="muted">Permitted APs</span> ${this._apScopeText(s)}</div>
          <div>
            <span class="muted">Carrying clients now</span>
            ${carrying.size ? [...carrying].sort().join(", ") : "none"}
          </div>
        </div>
        ${s.findings.length
          ? html`<ul class="findings">
              ${s.findings.map((f) => this._renderFinding(f))}
            </ul>`
          : html`<p class="muted" style="margin:6px 0 0;">
              Nothing in this SSID's configuration refuses a client.
            </p>`}
      </div>
    `;
  }

  private _renderWifiJoin(o: NetworkOverview) {
    const w = o.wifi_join;
    const selected =
      this._wifiSsidFilter ?? (w.ssids.find((s) => s.likely_iot)?.ssid || "");
    const ssids = selected ? w.ssids.filter((s) => s.ssid === selected) : w.ssids;
    return html`
      <div class="card" id="wifi-join-card">
        <h3>Wi-Fi Join Diagnostics</h3>
        <p class="muted" style="margin-top:0;">
          No UniFi source records an association attempt or an authentication failure, so nothing
          here says a client failed. What it shows is the configuration that decides whether a join
          is permitted, which access points carry each SSID, and the wireless clients the
          controller knows but is not carrying now.
        </p>
        ${w.available
          ? html`
              <div class="wifi-filter">
                <label class="muted">SSID</label>
                <select
                  .value=${selected}
                  @change=${(e: Event) => {
                    this._wifiSsidFilter = (e.target as HTMLSelectElement).value;
                  }}
                >
                  <option value="">All SSIDs</option>
                  ${w.ssids.map((s) => html`<option value=${s.ssid}>${s.ssid}</option>`)}
                </select>
              </div>
              ${ssids.map((s) => this._renderSsidReadiness(o, s))}
            `
          : html`<div class="alert">
              The console did not return its Wi-Fi broadcasts, so no SSID configuration can be
              read. The list below still applies.
            </div>`}
        <h4>Known but not connected</h4>
        ${w.absent_available
          ? w.absent_clients.length
            ? html`
                <table>
                  <thead>
                    <tr>
                      <th>Client</th>
                      <th>MAC</th>
                      <th>Last SSID</th>
                      <th>Last seen</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${w.absent_clients.map(
                      (c) => html`
                        <tr>
                          <td>${c.name}</td>
                          <td class="mono">${c.mac}</td>
                          <td>${c.ssid ?? "—"}</td>
                          <td>${this._fmtLastSeen(c.last_seen)}</td>
                        </tr>
                      `
                    )}
                  </tbody>
                </table>
              `
            : html`<p class="muted">
                Every wireless client the controller knows is connected right now.
              </p>`
          : html`<p class="muted">
              This list comes from the core UniFi integration's all-clients collection, which is not
              loaded. A client that has never associated appears in no collection at all, so its
              absence here is not evidence that it is fine.
            </p>`}
      </div>
    `;
  }

  private _renderSsid(o: NetworkOverview) {
    if (!o.clients_per_ssid.length) return nothing;
    const max = Math.max(...o.clients_per_ssid.map((s) => s.count), 1);
    return html`
      <div class="card">
        <h3>Clients per SSID <span class="muted" style="font-weight:400;font-size:12px;">— click to filter the table</span></h3>
        <div class="ssid-list">
          ${o.clients_per_ssid.map(
            (s) => html`
              <div
                class="ssid-row clickable ${this._clientSsidFilter === s.ssid ? "active" : ""}"
                @click=${() => this._selectSsid(s.ssid)}
                title="Filter Clients to ${s.ssid}"
              >
                <span class="name">${s.ssid}</span>
                <span class="bar"><span style="width:${(s.count / max) * 100}%"></span></span>
                <span class="count">${s.count}</span>
              </div>
            `
          )}
        </div>
      </div>
    `;
  }

  // IP addresses sort via localeCompare numeric:true (10.0.0.9 < 10.0.0.10).
  private static readonly CLIENT_SORT: Record<string, (r: NetworkClientRow) => unknown> = {
    name: (r) => r.name,
    ipv4: (r) => r.ipv4,
    ipv6: (r) => r.ipv6,
    mac: (r) => r.mac,
    vlan: (r) => (r.vlan == null || r.vlan === "" ? null : Number(r.vlan)),
    ssid: (r) => r.ssid ?? (r.wired ? "wired" : null),
    uptime: (r) => r.uptime,
    bandwidth: (r) => r.bandwidth?.total_bytes ?? null,
    last_seen: (r) => r.last_seen,
    integration: (r) => r.integration_match?.domain ?? null,
  };

  private _colHeaders() {
    const s = this._clientSort;
    const on = (next: SortState) => {
      this._clientSort = next;
      this._clientPage = 0;
    };
    return html`
      <tr>
        ${sortableTh("Client", "name", s, on)}
        ${sortableTh("IPv4", "ipv4", s, on)}
        ${sortableTh("IPv6", "ipv6", s, on)}
        ${sortableTh("MAC", "mac", s, on)}
        ${sortableTh("VLAN", "vlan", s, on, { numeric: true })}
        ${sortableTh("SSID", "ssid", s, on)}
        ${sortableTh("Uptime", "uptime", s, on, { numeric: true })}
        ${sortableTh("Bandwidth", "bandwidth", s, on)}
        ${sortableTh("Last Seen", "last_seen", s, on)}
        ${sortableTh("Integration", "integration", s, on)}
        <th></th>
      </tr>
    `;
  }

  private _renderRow(row: NetworkClientRow | NetworkDeviceRow, opts: { model?: boolean } = {}) {
    const dev = row as NetworkDeviceRow;
    return html`
      <tr>
        <td>
          <div style="font-weight:600;">${row.name}</div>
          ${!opts.model && !row.wired
            ? html`<div class="muted" style="font-size:11px;">wireless</div>`
            : opts.model && dev.state
              ? html`<div class="muted" style="font-size:11px;">${dev.state.toLowerCase()}</div>`
              : nothing}
        </td>
        <td class="mono">${row.ipv4 ?? "—"}</td>
        <td class="mono">${row.ipv6 ?? "—"}</td>
        <td class="mono">${row.mac ?? "—"}</td>
        <td class="num">${this._fmtVlan(row.vlan)}</td>
        <td>${row.ssid ?? (row.wired ? html`<span class="muted">wired</span>` : "—")}</td>
        ${opts.model ? html`<td>${dev.model ?? "—"}</td>` : nothing}
        <td class="num">${this._fmtUptime(row.uptime)}</td>
        <td>${this._fmtBandwidth(row.bandwidth)}</td>
        <td>${this._fmtLastSeen(row.last_seen)}</td>
        <td>${this._renderMatch(row)}</td>
        ${opts.model
          ? nothing
          : html`<td style="white-space:nowrap;">
              ${row.mac
                ? html`<button class="ha-btn" title="Presence history" @click=${() => this._openClientHistory(row)}>
                      History
                    </button>
                    <button class="ha-btn" title="Contain this client on the gateway" @click=${() => this._openContain(row)}>
                      Contain
                    </button>`
                : nothing}
            </td>`}
      </tr>
    `;
  }

  private _fmtWhen(ms: number): string {
    return new Date(ms).toLocaleString();
  }

  private _renderSeverity(sev: string) {
    const cls = sev === "high" ? "high" : sev === "medium" ? "medium" : "low";
    return html`<span class="pill ${cls}"><span class="dot"></span>${sev}</span>`;
  }

  private _renderEndpoint(e: UniFiThreatRow["src"]) {
    if (!e?.ip) return html`<span class="muted">—</span>`;
    return html`<span class="mono">${e.ip}${e.port != null ? `:${e.port}` : ""}</span>${e.country
        ? html` <span class="muted">${e.country}</span>`
        : nothing}`;
  }

  private _renderThreats() {
    const sum = this._historySummary;
    if (this._historyError)
      return html`<div class="alert">Could not load the UniFi history: ${this._historyError}</div>`;
    if (!sum) return html`<div class="empty">Loading history…</div>`;
    if (!sum.enabled && !sum.threats_stored && !sum.client_events_stored) {
      return html`
        <div class="card">
          <h3>UniFi monitor is off</h3>
          <p class="muted" style="font-size:13px;line-height:1.6;">
            Turn on the UniFi monitor in <strong>Settings</strong> to record IPS threat events and
            client connects, disconnects and roams. It polls the console on the interval you choose
            (60 seconds by default) and keeps the history in its own file.
          </p>
          <button class="ha-btn" @click=${() => navigate(this, "settings")}>Open Settings</button>
        </div>
      `;
    }
    const poll = sum.last_poll;
    const ev = sum.client_events_24h;
    const sev = sum.threats_by_severity_24h;
    return html`
      <div class="card">
        <h3>Threat events (last 24 hours: ${sum.threats_24h})</h3>
        ${!sum.enabled
          ? html`<div class="alert">The monitor is off; this is what it recorded before it was turned off.</div>`
          : nothing}
        ${poll?.threats_source === "ssh" || poll?.threats_degraded
          ? html`<div class="alert">
              The console refused the threat-event read, so these come from the gateway's block log over
              SSH: blocks only, without signatures. Alerts the gateway did not block are not shown.
            </div>`
          : nothing}
        ${poll?.threats_error ? html`<div class="alert">Last threat read: ${poll.threats_error}</div>` : nothing}
        ${poll?.clients_error ? html`<div class="alert">Last client read: ${poll.clients_error}</div>` : nothing}
        <div class="note">
          High ${sev.high ?? 0}, medium ${sev.medium ?? 0}, low ${sev.low ?? 0}. Clients: ${ev.connected} connected,
          ${ev.disconnected} disconnected, ${ev.roamed} roamed, ${ev.moved} moved in 24 hours;
          ${sum.clients_connected} of ${sum.clients_tracked} tracked clients online.
          ${poll ? html`Last poll ${this._fmtWhen(poll.at)}${poll.threats_source ? ` (source ${poll.threats_source})` : ""}.` : nothing}
          ${sum.top_sources_24h.length
            ? html`<br />Top sources: ${sum.top_sources_24h.map((t) => `${t.ip} (${t.count})`).join(", ")}`
            : nothing}
        </div>
        <div class="filters">
          <label
            >Severity
            <select
              .value=${this._threatSeverity}
              @change=${(e: Event) => {
                this._threatSeverity = (e.target as HTMLSelectElement).value as UniFiThreatSeverity | "";
                void this._loadHistory();
              }}
            >
              <option value="">All</option>
              <option value="high">High</option>
              <option value="medium">Medium</option>
              <option value="low">Low</option>
            </select>
          </label>
          <label
            >Action
            <select
              .value=${this._threatAction}
              @change=${(e: Event) => {
                this._threatAction = (e.target as HTMLSelectElement).value as "alert" | "block" | "";
                void this._loadHistory();
              }}
            >
              <option value="">All</option>
              <option value="block">Blocked</option>
              <option value="alert">Alert only</option>
            </select>
          </label>
          <label>
            <input
              type="checkbox"
              .checked=${this._threatShowIgnored}
              @change=${(e: Event) => {
                this._threatShowIgnored = (e.target as HTMLInputElement).checked;
                void this._loadHistory();
              }}
            />
            Show ignored
          </label>
        </div>
        <div class="toolbar">
          <input
            type="text"
            placeholder="Exact IP or MAC, then Enter"
            .value=${this._threatAddress}
            @input=${(e: Event) => (this._threatAddress = (e.target as HTMLInputElement).value)}
            @keydown=${(e: KeyboardEvent) => {
              if (e.key === "Enter") void this._loadHistory();
            }}
          />
        </div>
        ${this._threats.length === 0
          ? html`<div class="empty">No threat events match.</div>`
          : html`
              <div class="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Time</th>
                      <th>Severity</th>
                      <th>Action</th>
                      <th>Signature</th>
                      <th>Source</th>
                      <th>Destination</th>
                      <th>Read from</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${this._threats.map(
                      (t) => html`
                        <tr class=${t.ignored ? "row-disabled" : ""}>
                          <td>${this._fmtWhen(t.ts)}</td>
                          <td>${this._renderSeverity(t.severity)}</td>
                          <td>${t.action}</td>
                          <td>
                            <div>${t.signature ?? "—"}${t.ignored ? html` <span class="muted">(ignored)</span>` : nothing}</div>
                            ${t.category ? html`<div class="muted" style="font-size:11px;">${t.category}</div>` : nothing}
                          </td>
                          <td>${this._renderEndpoint(t.src)}</td>
                          <td>${this._renderEndpoint(t.dst)}</td>
                          <td>${t.source === "ssh" ? "block log (SSH)" : "console"}</td>
                        </tr>
                      `
                    )}
                  </tbody>
                </table>
              </div>
            `}
      </div>
    `;
  }

  private _describeEvent(e: UniFiClientEvent): string {
    switch (e.kind) {
      case "connected":
        return `Connected${e.to_name ? ` to ${e.to_name}` : ""}${e.ssid ? ` on ${e.ssid}` : ""}` +
          (e.away_s != null ? ` after ${this._fmtUptime(e.away_s)} away` : "");
      case "disconnected":
        return `Disconnected${e.duration_s != null ? ` after ${this._fmtUptime(e.duration_s)}` : ""}`;
      case "roamed":
        return `Roamed from ${e.from_name ?? "?"} to ${e.to_name ?? "?"}`;
      case "moved":
        return `Moved from ${e.from_name ?? "?"} to ${e.to_name ?? "?"}`;
      default:
        return e.kind;
    }
  }

  private _renderClientHistory() {
    const h = this._clientHistory;
    if (!h) return nothing;
    return html`
      <div class="card">
        <h3>
          History for ${h.row.name}
          <button class="ha-btn" style="float:right;" @click=${() => (this._clientHistory = null)}>Close</button>
        </h3>
        ${h.error
          ? html`<div class="alert">${h.error}</div>`
          : h.events == null
            ? html`<div class="empty">Loading…</div>`
            : h.events.length === 0
              ? html`<div class="empty">
                  No events recorded for this client. The monitor records changes only while it is on, and
                  the first read after turning it on is a baseline.
                </div>`
              : html`<div class="table-wrap">
                  <table>
                    <tbody>
                      ${h.events.map(
                        (e) => html`<tr>
                          <td style="white-space:nowrap;">${this._fmtWhen(e.ts)}</td>
                          <td>${this._describeEvent(e)}</td>
                        </tr>`
                      )}
                    </tbody>
                  </table>
                </div>`}
      </div>
    `;
  }

  private _renderContainDialog() {
    const row = this._containFor;
    if (!row) return nothing;
    const plan = this._containPlan;
    const preset = CONTAINMENT_PRESETS.find((p) => p.value === this._containPreset);
    return html`
      <div class="card">
        <h3>
          Contain ${row.name} <span class="muted mono" style="font-size:12px;">${row.mac}</span>
          <button class="ha-btn" style="float:right;" @click=${() => (this._containFor = null)}>Close</button>
        </h3>
        <div class="filters">
          <label
            >Preset
            <select
              .value=${this._containPreset}
              @change=${(e: Event) => {
                this._containPreset = (e.target as HTMLSelectElement).value as ContainmentPreset;
                this._containPlan = null;
              }}
            >
              ${CONTAINMENT_PRESETS.map(
                (p) => html`<option value=${p.value} ?selected=${p.value === this._containPreset}>${p.label}</option>`
              )}
            </select>
          </label>
          <button class="ha-btn" ?disabled=${this._containBusy} @click=${() => this._previewContain()}>
            Preview
          </button>
        </div>
        <div class="note">${preset?.help}</div>
        ${this._containError ? html`<div class="alert">${this._containError}</div>` : nothing}
        ${this._containDone ? html`<div class="note"><strong>${this._containDone}</strong></div>` : nothing}
        ${plan
          ? html`
              <div class="note">
                ${plan.client.name ?? plan.mac} at <span class="mono">${plan.client.ip}</span> on
                ${plan.client.network ?? "?"}, zone ${plan.zones.client.name ?? plan.zones.client.id}. The preview
                writes nothing.
              </div>
              <ul style="font-size:13px;">
                ${[...plan.policies, ...plan.acl_rules].map(
                  (p) => html`<li>
                    ${CONTAINMENT_ROLE_TEXT[p.role] ?? p.role}
                    <span class="muted">(${String(p.body.name ?? "")})</span>
                  </li>`
                )}
              </ul>
              ${plan.limits.map((l) => html`<div class="note">Limit: ${l}</div>`)}
              <div class="note">Undo: ${plan.undo}</div>
              ${plan.write_enabled
                ? html`<button class="ha-btn danger" ?disabled=${this._containBusy} @click=${() => this._applyContain()}>
                    Contain
                  </button>`
                : html`<div class="alert">
                    UniFi write-back is off or has no write key, so this can only be previewed. Turn it on in
                    Settings with a separate write-scoped key to apply it.
                  </div>`}
            `
          : nothing}
      </div>
    `;
  }

  private _renderClientsTable(o: NetworkOverview) {
    // Distinct VLAN / SSID option lists, drawn from the live client set.
    const vlans = Array.from(
      new Set(o.clients.map((c) => (c.vlan == null || c.vlan === "" ? null : String(c.vlan))).filter(Boolean))
    ).sort((a, b) => Number(a) - Number(b)) as string[];
    const ssids = Array.from(
      new Set(o.clients.map((c) => c.ssid).filter(Boolean))
    ).sort() as string[];

    let filtered = this._filter(o.clients, this._clientSearch);
    if (this._clientVlanFilter)
      filtered = filtered.filter((c) => String(c.vlan ?? "") === this._clientVlanFilter);
    if (this._clientSsidFilter) filtered = filtered.filter((c) => c.ssid === this._clientSsidFilter);
    filtered = sortRows(filtered, this._clientSort, HaSocNetworkView.CLIENT_SORT);

    const page = this._paginate(filtered, this._clientPage, this._clientPageSize);
    return html`
      <div class="card" id="clients-card">
        <h3>Clients (${filtered.length})</h3>
        <div class="filters">
          <label
            >VLAN
            <select
              .value=${this._clientVlanFilter}
              @change=${(e: Event) => {
                this._clientVlanFilter = (e.target as HTMLSelectElement).value;
                this._clientPage = 0;
              }}
            >
              <option value="">All</option>
              ${vlans.map((v) => html`<option value=${v} ?selected=${v === this._clientVlanFilter}>${v}</option>`)}
            </select>
          </label>
          <label
            >SSID
            <select
              .value=${this._clientSsidFilter}
              @change=${(e: Event) => {
                this._clientSsidFilter = (e.target as HTMLSelectElement).value;
                this._clientPage = 0;
              }}
            >
              <option value="">All</option>
              ${ssids.map((s) => html`<option value=${s} ?selected=${s === this._clientSsidFilter}>${s}</option>`)}
            </select>
          </label>
          ${this._clientVlanFilter
            ? html`<span class="active-filter" @click=${() => (this._clientVlanFilter = "")}
                >VLAN ${this._clientVlanFilter} ✕</span
              >`
            : nothing}
          ${this._clientSsidFilter
            ? html`<span class="active-filter" @click=${() => (this._clientSsidFilter = "")}
                >SSID ${this._clientSsidFilter} ✕</span
              >`
            : nothing}
        </div>
        <div class="toolbar">
          <input
            type="text"
            placeholder="Search client, IP, MAC, SSID, integration…"
            .value=${this._clientSearch}
            @input=${(e: Event) => {
              this._clientSearch = (e.target as HTMLInputElement).value;
              this._clientPage = 0;
            }}
          />
        </div>
        ${filtered.length === 0
          ? html`<div class="empty">No clients match.</div>`
          : html`
              <div class="table-wrap">
                <table>
                  <thead>
                    ${this._colHeaders()}
                  </thead>
                  <tbody>
                    ${page.map((r) => this._renderRow(r))}
                  </tbody>
                </table>
              </div>
              ${this._renderPager(
                filtered.length,
                this._clientPage,
                this._clientPageSize,
                (p) => (this._clientPage = p),
                (s) => {
                  this._clientPageSize = s;
                  this._clientPage = 0;
                }
              )}
            `}
        <div class="note">
          Columns shown as “—” aren't reported by this controller's API for that row.
          VLAN, IPv6, SSID, bandwidth, and last-seen availability depend on the UniFi
          firmware/API version.
        </div>
      </div>
    `;
  }

  private static readonly DEVICE_SORT: Record<string, (r: NetworkDeviceRow) => unknown> = {
    name: (r) => r.name,
    ipv4: (r) => r.ipv4,
    mac: (r) => r.mac,
    vlan: (r) => (r.vlan == null || r.vlan === "" ? null : Number(r.vlan)),
    model: (r) => r.model,
    firmware: (r) => r.firmware_updatable,
    bandwidth: (r) => r.bandwidth?.total_bytes ?? null,
    last_seen: (r) => r.last_seen,
    integration: (r) => r.integration_match?.domain ?? null,
  };

  private _renderDevicesTable(o: NetworkOverview) {
    const filtered = sortRows(
      this._filter(o.devices, this._deviceSearch),
      this._deviceSort,
      HaSocNetworkView.DEVICE_SORT
    );
    const page = this._paginate(filtered, this._devicePage, this._devicePageSize);
    const s = this._deviceSort;
    const on = (next: SortState) => {
      this._deviceSort = next;
      this._devicePage = 0;
    };
    return html`
      <div class="card">
        <h3>Network Devices (${filtered.length})</h3>
        <div class="toolbar">
          <input
            type="text"
            placeholder="Search device, IP, MAC, integration…"
            .value=${this._deviceSearch}
            @input=${(e: Event) => {
              this._deviceSearch = (e.target as HTMLInputElement).value;
              this._devicePage = 0;
            }}
          />
        </div>
        ${filtered.length === 0
          ? html`<div class="empty">No network devices match.</div>`
          : html`
              <div class="table-wrap">
                <table>
                  <thead>
                    <tr>
                      ${sortableTh("Device", "name", s, on)}
                      ${sortableTh("IPv4", "ipv4", s, on)}
                      ${sortableTh("MAC", "mac", s, on)}
                      ${sortableTh("VLAN", "vlan", s, on, { numeric: true })}
                      ${sortableTh("Model", "model", s, on)}
                      ${sortableTh("Firmware", "firmware", s, on)}
                      ${sortableTh("Bandwidth", "bandwidth", s, on)}
                      ${sortableTh("Last Seen", "last_seen", s, on)}
                      ${sortableTh("Integration", "integration", s, on)}
                    </tr>
                  </thead>
                  <tbody>
                    ${page.map((r) => this._renderDeviceRow(r))}
                  </tbody>
                </table>
              </div>
              ${this._renderPager(
                filtered.length,
                this._devicePage,
                this._devicePageSize,
                (p) => (this._devicePage = p),
                (s) => {
                  this._devicePageSize = s;
                  this._devicePage = 0;
                }
              )}
            `}
      </div>
    `;
  }

  private _renderFirmware(u: boolean | null) {
    if (u == null) return html`<span class="muted">—</span>`;
    return u
      ? html`<span style="color:var(--status-warning);font-weight:600;">Update available</span>`
      : html`<span class="muted">Up to date</span>`;
  }

  private _renderDeviceRow(d: NetworkDeviceRow) {
    return html`
      <tr>
        <td>
          <div style="font-weight:600;">${d.name}</div>
          ${d.state ? html`<div class="muted" style="font-size:11px;">${d.state.toLowerCase()}</div>` : nothing}
        </td>
        <td class="mono">${d.ipv4 ?? "—"}</td>
        <td class="mono">${d.mac ?? "—"}</td>
        <td class="num">${this._fmtVlan(d.vlan)}</td>
        <td>${d.model ?? "—"}</td>
        <td>${this._renderFirmware(d.firmware_updatable)}</td>
        <td>${this._fmtBandwidth(d.bandwidth)}</td>
        <td>${this._fmtLastSeen(d.last_seen)}</td>
        <td>${this._renderMatch(d)}</td>
      </tr>
    `;
  }

  private _renderPager(
    total: number,
    page: number,
    size: number | "all",
    setPage: (p: number) => void,
    setSize: (s: number | "all") => void
  ) {
    const pages = size === "all" ? 1 : Math.max(1, Math.ceil(total / size));
    return html`
      <div class="footer">
        <button class="ha-btn" ?disabled=${page <= 0} @click=${() => setPage(page - 1)}>Prev</button>
        <span>Page ${page + 1} of ${pages}</span>
        <button class="ha-btn" ?disabled=${page >= pages - 1} @click=${() => setPage(page + 1)}>
          Next
        </button>
        <select
          @change=${(e: Event) => {
            const v = (e.target as HTMLSelectElement).value;
            setSize(v === "all" ? "all" : Number(v));
          }}
        >
          ${PAGE_SIZE_OPTIONS.map(
            (opt) => html`<option value=${String(opt)} ?selected=${opt === size}>${
              opt === "all" ? "All" : `${opt} / page`
            }</option>`
          )}
        </select>
      </div>
    `;
  }

  private _renderProtectCard(o: NetworkOverview) {
    const p = o.protect;
    if (!p.configured) return nothing;
    if (!p.reachable)
      return html`
        <div class="card">
          <h3>UniFi Protect</h3>
          <div class="muted" style="font-size:13px;">
            Configured but not reachable${p.error ? html` — ${p.error}` : ""}.
          </div>
        </div>
      `;
    return html`
      <div class="card">
        <h3>
          UniFi Protect
          <span class="muted" style="font-weight:400;font-size:12px;">
            —
            <span class="dot ${p.cameras_online === p.camera_count ? "good" : "bad"}"></span>
            ${p.cameras_online} / ${p.camera_count} cameras online
          </span>
        </h3>
        ${this._renderProtectDevices(p.cameras)}
      </div>
      ${this._renderProtectEvents(p)}
    `;
  }

  private _renderProtectDevices(cameras: ProtectCamera[]) {
    if (!cameras.length) return html`<div class="empty">No Protect devices reported.</div>`;
    const s = this._protectSort;
    const on = (n: SortState) => (this._protectSort = n);
    const rows = sortRows(cameras.slice(), s, {
      name: (c) => c.name,
      ip: (c) => c.ip,
      mac: (c) => c.mac,
      recording: (c) => c.is_recording,
      last_ring: (c) => c.last_ring,
      channels: (c) => c.channel_count,
    });
    return html`
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              ${sortableTh("Name", "name", s, on)}
              ${sortableTh("IP", "ip", s, on)}
              ${sortableTh("MAC", "mac", s, on)}
              ${sortableTh("Recording", "recording", s, on)}
              ${sortableTh("Last Ring", "last_ring", s, on)}
              ${sortableTh("Channels", "channels", s, on)}
              <th></th>
            </tr>
          </thead>
          <tbody>
            ${rows.map((c) => {
              // One scheme check serves both cells for this camera row.
              const link = safeExternalHref(c.link);
              return html`
                <tr>
                  <td>
                    <div style="font-weight:600;">
                      ${link
                        ? html`<a class="thumb-link" href=${link} target="_blank" rel="noopener"
                            >${c.name} ↗</a
                          >`
                        : c.name}
                    </div>
                    ${c.state
                      ? html`<div class="muted" style="font-size:11px;">${c.state.toLowerCase()}</div>`
                      : nothing}
                  </td>
                  <td class="mono">${c.ip ?? "—"}</td>
                  <td class="mono">${c.mac ?? "—"}</td>
                  <td>
                    ${c.is_recording == null
                      ? html`<span class="muted">—</span>`
                      : c.is_recording
                        ? html`<span class="dot bad"></span>Recording`
                        : html`<span class="muted">Off</span>`}
                  </td>
                  <td>${this._fmtLastSeen(c.last_ring)}</td>
                  <td title=${c.channels.join(", ")}>
                    ${c.channel_count
                      ? `${c.channel_count}${c.channels.length ? ` (${c.channels.join(", ")})` : ""}`
                      : "—"}
                  </td>
                  <td>
                    ${link
                      ? html`<a class="thumb-link" href=${link} target="_blank" rel="noopener">Open ↗</a>`
                      : nothing}
                  </td>
                </tr>
              `;
            })}
          </tbody>
        </table>
      </div>
      <div class="note">
        Device names link to that camera on the Protect console
        (<code>https://&lt;host&gt;/protect/dashboard/devices/&lt;id&gt;</code>).
      </div>
    `;
  }

  private _fmtDuration(seconds: number | null): string {
    if (seconds == null) return "—";
    if (seconds < 60) return `${seconds}s`;
    const m = Math.floor(seconds / 60);
    const s = seconds % 60;
    if (m < 60) return `${m}m ${s}s`;
    const h = Math.floor(m / 60);
    return `${h}h ${m % 60}m`;
  }

  private _renderProtectEvents(p: NetworkOverview["protect"]) {
    return html`
      <div class="card">
        <h3>Events &amp; AI Smart Detections <span class="muted" style="font-weight:400;font-size:12px;">— last 24h</span></h3>
        ${p.events_error
          ? html`<div class="note" style="font-size:13px;">${p.events_error}</div>`
          : !p.events.length
            ? html`<div class="empty">No events in the last 24 hours.</div>`
            : html`
                <div class="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        ${sortableTh("Type", "type", this._eventSort, (n) => (this._eventSort = n))}
                        ${sortableTh("Smart Detections", "detections", this._eventSort, (n) => (this._eventSort = n))}
                        ${sortableTh("Score", "score", this._eventSort, (n) => (this._eventSort = n), { numeric: true })}
                        ${sortableTh("Start", "start", this._eventSort, (n) => (this._eventSort = n))}
                        ${sortableTh("Duration", "duration", this._eventSort, (n) => (this._eventSort = n), { numeric: true })}
                        <th>Thumbnail</th>
                        ${sortableTh("License Plate", "plate", this._eventSort, (n) => (this._eventSort = n))}
                      </tr>
                    </thead>
                    <tbody>
                      ${sortRows(p.events.slice(), this._eventSort, {
                        type: (e) => e.type,
                        detections: (e) => e.smart_detect_types.join(", ") || null,
                        score: (e) => e.score,
                        start: (e) => e.start,
                        duration: (e) => e.duration,
                        plate: (e) => e.license_plate,
                      }).map(
                        (e) => html`
                          <tr>
                            <td>${e.type ?? "—"}</td>
                            <td>
                              ${e.smart_detect_types.length
                                ? html`<span class="chips"
                                    >${e.smart_detect_types.map((t) => html`<span class="chip">${t}</span>`)}</span
                                  >`
                                : html`<span class="muted">—</span>`}
                            </td>
                            <td class="num">${e.score == null ? "—" : e.score}</td>
                            <td>${this._fmtLastSeen(e.start)}</td>
                            <td class="num">${this._fmtDuration(e.duration)}</td>
                            <td>
                              ${safeExternalHref(e.thumbnail_link)
                                ? html`<a
                                    class="thumb-link"
                                    href=${safeExternalHref(e.thumbnail_link)!}
                                    target="_blank"
                                    rel="noopener"
                                    >view ↗</a
                                  >`
                                : e.thumbnail
                                  ? html`<span class="muted" title="Thumbnail exists but needs an authenticated fetch">available</span>`
                                  : html`<span class="muted">—</span>`}
                            </td>
                            <td>${e.license_plate ? html`<span class="plate">${e.license_plate}</span>` : html`<span class="muted">—</span>`}</td>
                          </tr>
                        `
                      )}
                    </tbody>
                  </table>
                </div>
              `}
      </div>
    `;
  }
}
