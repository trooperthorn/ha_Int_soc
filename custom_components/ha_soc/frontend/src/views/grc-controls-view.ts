import { LitElement, html, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant } from "../types";
import { sharedStyles } from "../styles";
import { GrcControl, GrcControlsReport, GrcResult, fetchGrcControls } from "../data/ha-soc-ws";

const RESULTS: Record<GrcResult, { label: string; pill: string }> = {
  fail: { label: "Fail", pill: "high" },
  partial: { label: "Partial", pill: "medium" },
  not_assessed: { label: "Not assessed", pill: "info" },
  pass: { label: "Pass", pill: "good" },
};
const ORDER: GrcResult[] = ["fail", "partial", "not_assessed", "pass"];

/** Compliance > Controls: the automated checks in grc_controls.py, worst first. Read-only. */
@customElement("ha-soc-grc-controls-view")
export class HaSocGrcControlsView extends LitElement {
  @property({ attribute: false }) hass!: HomeAssistant;

  static styles = sharedStyles;

  @state() private _report: GrcControlsReport | null = null;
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
      this._report = await fetchGrcControls(this.hass);
    } catch (err: any) {
      this._error = err?.message ?? String(err);
    } finally {
      this._loading = false;
    }
  }

  private _renderRow(control: GrcControl) {
    const result = RESULTS[control.result];
    return html`
      <tr>
        <td>
          <strong>${control.id}</strong>
          <div class="muted" style="font-size:12px;">${control.soc2.join(", ")}</div>
        </td>
        <td>
          <div>${control.title}</div>
          <div class="muted" style="font-size:12px;">${control.rule}</div>
        </td>
        <td><span class="pill ${result.pill}"><span class="dot"></span>${result.label}</span></td>
        <td>
          <div>${control.summary}</div>
          ${control.open_findings
            ? html`<div class="muted" style="font-size:12px;">${control.open_findings} open linked findings</div>`
            : nothing}
        </td>
      </tr>
    `;
  }

  render() {
    if (this._loading) return html`<div class="empty">Running control checks…</div>`;
    if (this._error || !this._report) {
      return html`
        <div class="card" style="border:1px solid var(--error-color,#db4437);">
          <h3>Could not run the control checks</h3>
          <p style="font-size:13px;">${this._error ?? "The server returned no report."}</p>
          <button class="ha-btn" @click=${() => this._load()}>Retry</button>
        </div>
      `;
    }
    const report = this._report;
    const controls = [...report.controls].sort(
      (a, b) => ORDER.indexOf(a.result) - ORDER.indexOf(b.result) || a.id.localeCompare(b.id)
    );
    return html`
      <div class="card">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <h3 style="flex:1;margin:0;">Controls</h3>
          ${ORDER.map(
            (key) => html`<span class="pill ${RESULTS[key].pill}"
              ><span class="dot"></span>${RESULTS[key].label} ${report.summary[key] ?? 0}</span
            >`
          )}
          <button class="ha-btn" @click=${() => this._load()}>Re-run</button>
        </div>
        <p class="muted" style="font-size:12.5px;">
          Automated checks against NIST SP 800-53 controls, with the SOC 2 criteria each supports.
          A pass is engineering evidence for one part of a control, not an assessment or certification.
          Evaluated ${new Date(report.evaluated_at).toLocaleString()}.
        </p>
        <table>
          <thead>
            <tr>
              <th>Control</th>
              <th>Check</th>
              <th>Result</th>
              <th>Evidence</th>
            </tr>
          </thead>
          <tbody>
            ${controls.map((control) => this._renderRow(control))}
          </tbody>
        </table>
      </div>
    `;
  }
}
