import { LitElement, html, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant } from "../types";
import { sharedStyles } from "../styles";
import { devicesForIntegrationPath, navigateToHaPath } from "../nav";
import {
  EntityReliabilityCause,
  EntityReliabilityReport,
  EntityReliabilityRow,
  fetchEntityReliability,
} from "../data/ha-soc-ws";

const CAUSES: { cause: EntityReliabilityCause; title: string; help: string }[] = [
  {
    cause: "orphan",
    title: "Orphaned",
    help: "Restored from the entity registry at startup, but the loaded integration no longer provides it. If it is gone for good, delete it from its settings.",
  },
  {
    cause: "entry_not_loaded",
    title: "Integration not loaded",
    help: "The config entry that provides it failed to set up, is retrying, or is not loaded. Fix or reload the integration.",
  },
  {
    cause: "device_reachable",
    title: "Device reachable",
    help: "Another entity on the same device has a real state, so the device answers; the integration marks this one unavailable on purpose, for example a zone control while its zone is off.",
  },
  {
    cause: "source_offline",
    title: "Source offline",
    help: "The integration is loaded, or the entity has no config entry (YAML, templates), but the device or service behind it is not answering.",
  },
  {
    cause: "no_value",
    title: "No value yet",
    help: "Live, but it has not reported a value since Home Assistant started.",
  },
  {
    cause: "normal_unknown",
    title: "Unknown by design",
    help: "Buttons, scenes, events, notify and similar entities rest at unknown until they are used. The dashboard does not count them.",
  },
];

interface IntegrationGroup {
  key: string;
  title: string;
  platform: string | null;
  entryId: string | null;
  entryState: string | null;
  rows: EntityReliabilityRow[];
}

/** Drill-down behind the dashboard's Entity reliability card: every counted entity, grouped by cause, then integration. */
@customElement("ha-soc-entity-reliability-view")
export class HaSocEntityReliabilityView extends LitElement {
  @property({ attribute: false }) hass!: HomeAssistant;

  static styles = sharedStyles;

  @state() private _report: EntityReliabilityReport | null = null;
  @state() private _loading = true;
  @state() private _error: string | null = null;

  connectedCallback(): void {
    super.connectedCallback();
    this._load();
  }

  private async _load() {
    this._loading = true;
    this._error = null;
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

  private _groups(rows: EntityReliabilityRow[]): IntegrationGroup[] {
    const groups = new Map<string, IntegrationGroup>();
    for (const row of rows) {
      const key = row.config_entry_id ?? (row.platform ? `platform:${row.platform}` : "none");
      let group = groups.get(key);
      if (!group) {
        group = {
          key,
          title: row.config_entry_title ?? row.platform ?? "No integration (YAML or template)",
          platform: row.platform,
          entryId: row.config_entry_id,
          entryState: row.config_entry_state,
          rows: [],
        };
        groups.set(key, group);
      }
      group.rows.push(row);
    }
    return [...groups.values()].sort((a, b) => b.rows.length - a.rows.length || a.title.localeCompare(b.title));
  }

  private _renderGroup(group: IntegrationGroup) {
    return html`
      <div style="margin-top:12px;">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <strong>${group.title}</strong>
          ${group.platform && group.platform !== group.title
            ? html`<span class="muted" style="font-size:12px;">${group.platform}</span>`
            : nothing}
          ${group.entryState && group.entryState !== "loaded"
            ? html`<span class="pill high"><span class="dot"></span>${group.entryState}</span>`
            : nothing}
          <span class="muted" style="font-size:12px;">${group.rows.length}</span>
          ${group.entryId
            ? html`<button
                class="ha-btn"
                style="font-size:11.5px;margin-left:auto;"
                @click=${() => navigateToHaPath(devicesForIntegrationPath(group.entryId!))}
              >
                Integration devices
              </button>`
            : nothing}
        </div>
        <table>
          <thead>
            <tr>
              <th>Entity</th>
              <th>State</th>
              <th>Device</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            ${group.rows.map(
              (row) => html`
                <tr>
                  <td>
                    <div>${row.name}</div>
                    <div class="muted" style="font-size:12px;">${row.entity_id}</div>
                  </td>
                  <td>${row.state}</td>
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
      </div>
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
    return html`
      <div class="card">
        <div style="display:flex;align-items:center;gap:8px;">
          <h3 style="flex:1;margin:0;">Entity Reliability</h3>
          <button class="ha-btn" @click=${() => this._load()}>Refresh</button>
        </div>
        <p class="muted" style="font-size:12.5px;">
          Every entity whose state is unavailable or unknown right now, the same states the dashboard
          card counts, grouped by the likely cause. Entity ReMap is a different list: references that
          point at missing or disabled entities.
        </p>
      </div>
      ${CAUSES.map(({ cause, title, help }) => {
        const rows = report.entities.filter((row) => row.cause === cause);
        return html`
          <details class="card" ?open=${cause !== "normal_unknown" && rows.length > 0}>
            <summary class="card-summary">
              <h3>${title}</h3>
              <span class="pill"><span class="dot"></span>${report.counts[cause] ?? rows.length}</span>
            </summary>
            <p class="muted" style="font-size:12.5px;">${help}</p>
            ${rows.length
              ? html`<div>${this._groups(rows).map((group) => this._renderGroup(group))}</div>`
              : html`<div class="empty">None.</div>`}
          </details>
        `;
      })}
    `;
  }
}
