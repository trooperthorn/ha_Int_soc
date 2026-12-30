import { LitElement, html, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant } from "../types";
import { sharedStyles } from "../styles";
import { deviceDetailPath, devicesForIntegrationPath, navigateToHaPath } from "../nav";
import {
  DisablePrecheckResult,
  EntityReliabilityReport,
  EntityReliabilityRow,
  OutageKind,
  OutageLine,
  disablePrecheck,
  fetchEntityReliability,
} from "../data/ha-soc-ws";

const KINDS: Record<OutageKind, { label: string; help: string }> = {
  integration: {
    label: "Integration not loaded",
    help: "The integration failed to set up, is retrying, or is not loaded. Fix or reload it and its entities come back together.",
  },
  network: {
    label: "Bridge or network",
    help: "At least three devices, and at least half of this integration's devices, are out at once. Look first at what they share: a bridge, a server, a radio or the network.",
  },
  device: {
    label: "Device",
    help: "No entity of the integration this device belongs to has a reading from it.",
  },
  partial_device: {
    label: "Part of a device",
    help: "The device answers, but these entities are unavailable. This can be by design, for example a zone control while its zone is off.",
  },
  leftover: {
    label: "Left over",
    help: "Restored from the entity registry at startup, but the loaded integration does not provide them now. If they are gone for good, delete them from their settings.",
  },
  entity: {
    label: "Single entity",
    help: "Nothing else explains this one: it has no device, or its device still answers its own integration.",
  },
};

const PRECHECK_MAX_ENTITIES = 500;
// Entities that go within this time of each other went together.
const SAME_MOMENT_MS = 5 * 60 * 1000;

interface Usage {
  loading: boolean;
  error?: string;
  users?: { kind: string; name: string }[];
  notRead?: number;
}

const when = (iso: string) => new Date(iso).toLocaleString();

function sinceText(since: string, exact: boolean, latest: string): string {
  const from = exact ? when(since) : `at least ${when(since)}`;
  const spread = new Date(latest).getTime() - new Date(since).getTime();
  return spread > SAME_MOMENT_MS ? `since ${from}, the last one since ${when(latest)}` : `since ${from}`;
}

const plural = (count: number, one: string, many: string) => `${count.toLocaleString()} ${count === 1 ? one : many}`;

/** Drill-down behind the dashboard's Entity reliability card: one line per likely cause, then what is not an outage. */
@customElement("ha-soc-entity-reliability-view")
export class HaSocEntityReliabilityView extends LitElement {
  @property({ attribute: false }) hass!: HomeAssistant;

  static styles = sharedStyles;

  @state() private _report: EntityReliabilityReport | null = null;
  @state() private _loading = true;
  @state() private _error: string | null = null;
  @state() private _usage: Record<string, Usage> = {};

  connectedCallback(): void {
    super.connectedCallback();
    this._load();
  }

  private async _load() {
    this._loading = true;
    this._error = null;
    this._usage = {};
    try {
      this._report = await fetchEntityReliability(this.hass);
    } catch (err: any) {
      this._error = err?.message ?? String(err);
    } finally {
      this._loading = false;
    }
  }

  // Home Assistant's own entity settings dialog; the event must cross the panel's shadow root.
  private _openSettings(entityId: string) {
    this.dispatchEvent(
      new CustomEvent("hass-more-info", {
        detail: { entityId, view: "settings" },
        bubbles: true,
        composed: true,
      })
    );
  }

  // On request only: the server reads every automation, dashboard and stored configuration for it.
  private async _loadUsage(key: string, entityIds: string[]) {
    this._usage = { ...this._usage, [key]: { loading: true } };
    let usage: Usage;
    try {
      const users = new Map<string, { kind: string; name: string }>();
      let last: DisablePrecheckResult | undefined;
      for (let start = 0; start < entityIds.length; start += PRECHECK_MAX_ENTITIES) {
        last = await disablePrecheck(this.hass, entityIds.slice(start, start + PRECHECK_MAX_ENTITIES));
        for (const ref of last.entities.flatMap((entity) => entity.references)) {
          users.set(`${ref.kind}:${ref.name}`, { kind: ref.kind, name: ref.name });
        }
      }
      usage = { loading: false, users: [...users.values()], notRead: last?.sources_not_read.length ?? 0 };
    } catch (err: any) {
      usage = { loading: false, error: err?.message ?? String(err) };
    }
    this._usage = { ...this._usage, [key]: usage };
  }

  private _renderUsage(key: string, rows: EntityReliabilityRow[]) {
    const usage = this._usage[key];
    if (!usage || usage.loading) {
      return html`<button
        class="ha-btn"
        style="font-size:11.5px;"
        ?disabled=${usage?.loading ?? false}
        @click=${() => this._loadUsage(key, rows.map((row) => row.entity_id))}
      >
        ${usage?.loading ? "Looking…" : "What uses these?"}
      </button>`;
    }
    if (usage.error) return html`<p style="font-size:12.5px;">Could not look up what uses these: ${usage.error}</p>`;
    const users = usage.users ?? [];
    const automations = users.filter((user) => user.kind === "automation").length;
    return html`
      <p style="font-size:12.5px;">
        Used by ${plural(automations, "automation", "automations")} and
        ${plural(users.length - automations, "other place", "other places")}${users.length
          ? html`: ${users.map((user) => `${user.name} (${user.kind})`).join(", ")}`
          : nothing}.
        ${usage.notRead
          ? html`${plural(usage.notRead, "source", "sources")} could not be read, so there may be more.`
          : nothing}
      </p>
    `;
  }

  private _renderRows(rows: EntityReliabilityRow[]) {
    return html`
      <table>
        <thead>
          <tr>
            <th>Entity</th>
            <th>State</th>
            <th>Since</th>
            <th>Device</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          ${rows.map(
            (row) => html`
              <tr>
                <td>
                  <div>${row.name}</div>
                  <div class="muted" style="font-size:12px;">${row.entity_id}</div>
                </td>
                <td>${row.state}</td>
                <td>
                  ${row.since
                    ? html`${row.since_exact ? nothing : "at least "}${when(row.since)}`
                    : html`<span class="muted">not tracked</span>`}
                </td>
                <td>${row.device_name ?? html`<span class="muted">none</span>`}</td>
                <td style="text-align:right;">
                  <button class="ha-btn" style="font-size:11.5px;" @click=${() => this._openSettings(row.entity_id)}>
                    Settings
                  </button>
                </td>
              </tr>
            `
          )}
        </tbody>
      </table>
    `;
  }

  private _renderOutage(line: OutageLine, rows: EntityReliabilityRow[]) {
    const kind = KINDS[line.kind];
    return html`
      <details class="card">
        <summary class="card-summary">
          <div style="flex:1;min-width:0;">
            <h3>${line.title}</h3>
            <div class="muted" style="font-size:12px;">
              ${kind.label}${line.platform && line.platform !== line.title ? html` · ${line.platform}` : nothing} ·
              ${sinceText(line.since, line.since_exact, line.latest)}
            </div>
          </div>
          ${line.config_entry_state && line.config_entry_state !== "loaded"
            ? html`<span class="pill high"><span class="dot"></span>${line.config_entry_state}</span>`
            : nothing}
          ${line.devices_out
            ? html`<span class="pill">${line.devices_out} of ${line.devices_total} devices</span>`
            : nothing}
          <span class="pill">${plural(line.entity_count, "entity", "entities")}</span>
        </summary>
        <p class="muted" style="font-size:12.5px;">${kind.help}</p>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          ${this._renderUsage(line.key, rows)}
          ${line.config_entry_id
            ? html`<button
                class="ha-btn"
                style="font-size:11.5px;"
                @click=${() => navigateToHaPath(devicesForIntegrationPath(line.config_entry_id!))}
              >
                Integration devices
              </button>`
            : nothing}
        </div>
        <div>${this._renderRows(rows)}</div>
      </details>
    `;
  }

  private _renderSection(title: string, help: string, rows: EntityReliabilityRow[]) {
    return html`
      <details class="card">
        <summary class="card-summary">
          <h3>${title}</h3>
          <span class="pill">${rows.length.toLocaleString()}</span>
        </summary>
        <p class="muted" style="font-size:12.5px;">${help}</p>
        ${rows.length ? html`<div>${this._renderRows(rows)}</div>` : html`<div class="empty">None.</div>`}
      </details>
    `;
  }

  render() {
    if (this._loading) return html`<div class="empty">Loading entity reliability…</div>`;
    if (this._error || !this._report) {
      return html`
        <div class="card" style="border:1px solid var(--error-color,#db4437);">
          <h3>Could not load Entity Reliability</h3>
          <p style="font-size:13px;">${this._error ?? "The server returned no report."}</p>
          <button class="ha-btn" @click=${() => this._load()}>Retry</button>
        </div>
      `;
    }
    const report = this._report;
    const affected = report.outages.reduce((sum, line) => sum + line.entity_count, 0);
    return html`
      <div class="card">
        <div style="display:flex;align-items:center;gap:8px;">
          <h3 style="flex:1;margin:0;">
            ${plural(report.outages.length, "outage", "outages")},
            ${plural(affected, "unavailable entity", "unavailable entities")}
          </h3>
          <button class="ha-btn" @click=${() => this._load()}>Refresh</button>
        </div>
        <p class="muted" style="font-size:12.5px;">
          One line per likely cause. "Since at least" means the outage was already running when HA SOC
          first saw it. Entity ReMap is a different list: references that point at missing or disabled
          entities.
        </p>
        ${report.startup_settled
          ? nothing
          : html`<p style="font-size:13px;">
              Home Assistant is still starting, so this list is not complete yet.
            </p>`}
      </div>
      ${report.outages.length
        ? report.outages.map((line) =>
            this._renderOutage(line, report.entities.filter((row) => row.outage === line.key))
          )
        : html`<div class="card"><div class="empty">No outage past its grace period.</div></div>`}
      ${this._renderSection(
        "Settling",
        "Unavailable for less than 5 minutes, or less than 60 minutes on a battery device, which reports rarely. Not counted as an outage yet.",
        report.entities.filter((row) => row.settling)
      )}
      ${this._renderSection(
        "No value yet",
        "Live, but it has not reported a value since Home Assistant started.",
        report.entities.filter((row) => row.cause === "no_value")
      )}
      ${this._renderSection(
        "Unknown by design",
        "Buttons, scenes, events, notify and similar entities rest at unknown until they are used. The dashboard does not count them.",
        report.entities.filter((row) => row.cause === "normal_unknown")
      )}
      <details class="card">
        <summary class="card-summary">
          <h3>Devices with no entity</h3>
          <span class="pill">${report.devices_without_entities.length.toLocaleString()}</span>
        </summary>
        <p class="muted" style="font-size:12.5px;">
          For information, not a fault. A loaded integration registered these devices, but nothing in Home
          Assistant reads or controls them. Services, hubs and disabled devices are left out.
        </p>
        ${report.devices_without_entities.length
          ? html`<table>
              <thead>
                <tr>
                  <th>Device</th>
                  <th>Integration</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                ${report.devices_without_entities.map(
                  (device) => html`
                    <tr>
                      <td>${device.name}</td>
                      <td>${device.config_entry_title} <span class="muted">${device.platform}</span></td>
                      <td style="text-align:right;">
                        <button
                          class="ha-btn"
                          style="font-size:11.5px;"
                          @click=${() => navigateToHaPath(deviceDetailPath(device.device_id))}
                        >
                          Open
                        </button>
                      </td>
                    </tr>
                  `
                )}
              </tbody>
            </table>`
          : html`<div class="empty">None.</div>`}
      </details>
    `;
  }
}
