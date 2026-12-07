import { html, nothing } from "lit";
import { customElement, state } from "lit/decorators.js";
import { sharedStyles } from "../styles";
import { HaSocCustomizableView } from "../customizable-view";
import type { LayoutSection } from "../customize";
import { SortState, sortRows, sortableTh } from "../sortable";
import {
  BrokenEntityReference,
  DisablePrecheckResult,
  EntityRegistryEntry,
  EntityRemapApplyResult,
  EntityRemapLocation,
  EntityRemapReferenceItem,
  EntityRemapReport,
  EntryReferenceRewriteResult,
  StorageSourceNotRead,
  applyEntityRemap,
  disablePrecheck,
  fetchAccessInfo,
  fetchEntityReferenceScan,
  fetchEntityRegistry,
  findEntityRemapReferences,
  rewriteEntryReference,
} from "../data/ha-soc-ws";

const KIND_LABELS: Record<string, string> = {
  automation: "Automations",
  script: "Scripts",
  scene: "Scenes",
  dashboard: "Views (dashboards)",
  helper: "Helpers",
  integration: "Integration configuration (rewrite per location)",
  storage: "Integration storage (edit in that integration)",
  other: "Other (review manually)",
};

// Alias kept so existing references keep reading.
type ApplyResultWithBackups = EntityRemapApplyResult;

@customElement("ha-soc-entity-remap-view")
export class HaSocEntityRemapView extends HaSocCustomizableView {
  protected get viewId() {
    return "entity_remap";
  }

  static styles = sharedStyles;

  @state() private _entities: EntityRegistryEntry[] = [];
  @state() private _oldEntityId = "";
  @state() private _newEntityId = "";
  @state() private _report: EntityRemapReport | null = null;
  @state() private _finding = false;
  @state() private _applying = false;
  @state() private _applyResult: ApplyResultWithBackups | null = null;
  // The server refuses an apply without backup_acknowledged; the button stays disabled until confirmed.
  @state() private _backupAck = false;
  // A rejected apply renders here instead of an unhandled rejection.
  @state() private _applyError: string | null = null;
  @state() private _broken: BrokenEntityReference[] = [];
  @state() private _brokenLoading = true;
  // Non-null when _load failed; otherwise _brokenLoading would stay true forever.
  @state() private _brokenError: string | null = null;
  @state() private _brokenFilter: string | null = null;
  // Column sort for the "referenced but not found" table; null keeps the sweep order.
  @state() private _brokenSort: SortState | null = null;
  // Apply is owner-only server-side (find references is admin); false by default and on a failed lookup, fail closed.
  @state() private _isOwner = false;
  // Configured storage sources (Alarmo) the last sweep could not read; shown so an empty table is not an all-clear.
  @state() private _sourcesNotRead: StorageSourceNotRead[] = [];
  // Per-location rewrites of another integration's config entry carry their own acknowledgment, covering one rewrite.
  @state() private _entryAck = false;
  // "<entry_id>|<location label>" of the rewrite in flight, so only that button shows progress.
  @state() private _rewriting: string | null = null;
  @state() private _rewriteResult: EntryReferenceRewriteResult | null = null;
  @state() private _rewriteError: string | null = null;
  @state() private _precheckInput = "";
  @state() private _precheck: DisablePrecheckResult | null = null;
  @state() private _prechecking = false;
  @state() private _precheckError: string | null = null;

  private static readonly BROKEN_SORT: Record<string, (b: BrokenEntityReference) => unknown> = {
    entity_id: (b) => b.entity_id,
    // Sort on the first referrer's name, which the cell leads with.
    referenced_by: (b) => b.referenced_by[0]?.name ?? null,
    status: (b) => b.status ?? null,
  };
  // Constrain replacement suggestions to the Old entity's domain.
  @state() private _filterSameType = true;

  connectedCallback(): void {
    super.connectedCallback();
    this._load();
  }

  private async _load() {
    this._brokenLoading = true;
    this._brokenError = null;
    try {
      const [entities, scan, access] = await Promise.all([
        fetchEntityRegistry(this.hass),
        fetchEntityReferenceScan(this.hass),
        fetchAccessInfo(this.hass).catch(() => ({ is_owner: false })),
      ]);
      this._entities = entities;
      this._broken = scan.broken;
      this._sourcesNotRead = scan.sources_not_read ?? [];
      this._isOwner = !!access.is_owner;
    } catch (err: any) {
      this._brokenError = err?.message ?? String(err);
    } finally {
      this._brokenLoading = false;
    }
  }

  private _labelFor(entityId: string): string {
    const entry = this._entities.find((e) => e.entity_id === entityId);
    const name = entry?.name || entry?.original_name;
    return name ? `${name} (${entityId})` : entityId;
  }

  private async _refreshBroken() {
    const scan = await fetchEntityReferenceScan(this.hass);
    this._broken = scan.broken;
    this._sourcesNotRead = scan.sources_not_read ?? [];
  }

  private async _onFind() {
    if (!this._oldEntityId) return;
    this._finding = true;
    this._applyResult = null;
    this._applyError = null;
    this._rewriteResult = null;
    this._rewriteError = null;
    try {
      this._report = await findEntityRemapReferences(this.hass, this._oldEntityId);
      this._brokenFilter = this._oldEntityId;
    } finally {
      this._finding = false;
    }
  }

  private _onFixBroken(entityId: string) {
    this._oldEntityId = entityId;
    this._newEntityId = "";
    this._report = null;
    this._applyResult = null;
    this._applyError = null;
    this._onFind();
  }

  // Enters the id into the Old field without searching, and scrolls the remap card into view.
  private _selectOld(entityId: string) {
    this._oldEntityId = entityId;
    this._newEntityId = "";
    this._report = null;
    this._applyResult = null;
    this._applyError = null;
    this.updateComplete.then(() => {
      this.renderRoot?.querySelector("#remap-card")?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }

  private _domainOf(entityId: string): string {
    return entityId.includes(".") ? entityId.split(".", 1)[0] : "";
  }

  // Replacement suggestions, optionally constrained to the Old entity's domain.
  private _newEntityOptions(): EntityRegistryEntry[] {
    const domain = this._domainOf(this._oldEntityId);
    if (this._filterSameType && domain) {
      return this._entities.filter((e) => this._domainOf(e.entity_id) === domain);
    }
    return this._entities;
  }

  private _onClearBrokenFilter() {
    this._brokenFilter = null;
  }

  private _filteredBroken(): BrokenEntityReference[] {
    if (!this._brokenFilter) return this._broken;
    return this._broken.filter((b) => b.entity_id === this._brokenFilter);
  }

  private async _onApply() {
    if (!this._oldEntityId || !this._newEntityId) return;
    this._applying = true;
    this._applyError = null;
    try {
      const result = await applyEntityRemap(
        this.hass,
        this._oldEntityId,
        this._newEntityId,
        this._backupAck
      );
      // The acknowledgment covered this apply only; require a fresh one next run.
      this._backupAck = false;
      // _onFind() clears _applyResult, so refresh first and set the result last.
      await this._onFind();
      await this._refreshBroken();
      this._applyResult = result;
    } catch (err: any) {
      // Surface the server's own rejection instead of swallowing it.
      this._applyError = err?.message ?? err?.code ?? "Applying the remap failed.";
    } finally {
      this._applying = false;
    }
  }

  // One location of another integration's config entry; the server re-derives the location before writing.
  private async _onRewrite(item: EntityRemapReferenceItem, location: EntityRemapLocation) {
    if (!location.path || !this._newEntityId || !this._entryAck) return;
    this._rewriting = `${item.id}|${location.label}`;
    this._rewriteError = null;
    this._rewriteResult = null;
    try {
      const result = await rewriteEntryReference(
        this.hass,
        item.id,
        location.path,
        this._oldEntityId,
        this._newEntityId,
        this._entryAck
      );
      // The acknowledgment covered this one rewrite.
      this._entryAck = false;
      // _onFind() clears the rewrite result, so refresh first and set the result last.
      await this._onFind();
      await this._refreshBroken();
      this._rewriteResult = result;
    } catch (err: any) {
      this._rewriteError = err?.message ?? err?.code ?? "Rewriting the reference failed.";
    } finally {
      this._rewriting = null;
    }
  }

  private _renderLocations(item: EntityRemapReferenceItem) {
    if (!item.locations?.length) return nothing;
    const canRewrite =
      this._isOwner &&
      item.kind === "integration" &&
      !!this._newEntityId &&
      this._newEntityId !== this._oldEntityId &&
      this._domainOf(this._newEntityId) === this._domainOf(this._oldEntityId) &&
      this._entryAck;
    return html`
      <div style="margin-top:4px;">
        ${item.locations.map(
          (location) => html`
            <div style="display:flex;align-items:center;gap:8px;font-size:12px;margin-top:2px;">
              <code>${location.label}</code>
              ${location.active === false
                ? html`<span class="muted">(switched off in ${item.name})</span>`
                : nothing}
              ${item.kind === "integration" && this._isOwner && location.rewritable && location.path
                ? html`
                    <button
                      class="ha-btn"
                      ?disabled=${!canRewrite || this._rewriting !== null}
                      title=${canRewrite
                        ? `Rewrite this one location to ${this._newEntityId}`
                        : "Pick a replacement of the same domain and acknowledge the backup below first"}
                      @click=${() => this._onRewrite(item, location)}
                    >
                      ${this._rewriting === `${item.id}|${location.label}` ? "Rewriting…" : "Rewrite"}
                    </button>
                  `
                : nothing}
            </div>
          `
        )}
      </div>
    `;
  }

  private _renderKind(kind: string, items: EntityRemapReferenceItem[] | undefined) {
    if (!items?.length) return nothing;
    return html`
      <div style="margin-bottom:12px;">
        <div style="font-size:12px;font-weight:600;color:var(--secondary-text-color);margin-bottom:4px;">
          ${KIND_LABELS[kind] ?? kind} (${items.length})
        </div>
        <table>
          <tbody>
            ${items.map(
              (item) => html`
                <tr>
                  <td>
                    ${item.name}${item.entry_disabled
                      ? html` <span class="muted" style="font-size:12px;">(entry disabled)</span>`
                      : nothing}
                    ${this._renderLocations(item)}
                  </td>
                  <td>
                    <span class="tag ${item.editable ? "enforced" : "cosmetic"}">
                      ${item.editable ? "will fix" : item.rewritable ? "per location" : "manual review"}
                    </span>
                  </td>
                  <td class="muted" style="font-size:12px;">${item.reason ?? ""}</td>
                </tr>
              `
            )}
          </tbody>
        </table>
      </div>
    `;
  }

  private _renderSourcesNotRead(sources: StorageSourceNotRead[] | undefined) {
    if (!sources?.length) return nothing;
    return html`
      <p style="font-size:12.5px;color:var(--warning-color,#ffa600);">
        ${sources.map(
          (source) => html`${source.name}'s storage could not be read (${source.error ?? "unknown reason"}). `
        )}
        This result does not cover it.
      </p>
    `;
  }

  private _brokenStatus(b: BrokenEntityReference): string {
    if (b.status === "disabled") return b.disabled_by ? `disabled (by ${b.disabled_by})` : "disabled";
    return b.status ?? "missing";
  }

  private async _onPrecheck() {
    const ids = [...new Set(this._precheckInput.split(/[\s,]+/).map((s) => s.trim()).filter(Boolean))];
    if (!ids.length) return;
    this._prechecking = true;
    this._precheckError = null;
    try {
      this._precheck = await disablePrecheck(this.hass, ids);
    } catch (err: any) {
      this._precheck = null;
      this._precheckError = err?.message ?? err?.code ?? "The pre-check failed.";
    } finally {
      this._prechecking = false;
    }
  }

  render() {
    const report = this._report;
    const canApply =
      !!report &&
      report.editable_count > 0 &&
      !!this._newEntityId &&
      this._newEntityId !== this._oldEntityId &&
      this._backupAck;

    const sections: LayoutSection[] = [
      {
        id: "entity_remap",
        title: "Entity ReMap",
        hideable: false,
        render: () => html`
      <div class="card" id="remap-card">
        <h3>Entity ReMap</h3>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Home Assistant has no built-in way to do this: renaming or replacing an entity
          only ever touches the entity registry — every automation, script, scene,
          dashboard, and helper that still references the old entity_id keeps that exact
          string and silently breaks. Pick the broken/old entity and its replacement below
          to find every reference and fix the ones that are safely, structurally editable.
          A reference that only exists inside a template (<code>{{ states('...') }}</code>)
          is never rewritten automatically — it's flagged for you to fix by hand instead,
          since a text rewrite there risks corrupting the template or missing a dynamic
          reference. References stored in another integration's own configuration (a lock
          manager's lock, a ventilation controller's source sensors) are listed with each
          location; Apply never touches them, and the owner can rewrite them one location at a
          time. References in Alarmo's storage are listed for you to change in Alarmo itself.
        </p>

        <div class="toolbar" style="align-items:flex-end;">
          <div>
            <div class="muted" style="font-size:11px;margin-bottom:2px;">Old / broken entity</div>
            <input
              list="ha-soc-remap-old-entities"
              style="width:320px;"
              .value=${this._oldEntityId}
              placeholder="sensor.old_entity_id"
              @change=${(e: Event) => (this._oldEntityId = (e.target as HTMLInputElement).value.trim())}
            />
          </div>
          <div>
            <div class="muted" style="font-size:11px;margin-bottom:2px;">New / replacement entity</div>
            <input
              list="ha-soc-remap-new-entities"
              style="width:320px;"
              .value=${this._newEntityId}
              placeholder="sensor.new_entity_id"
              @change=${(e: Event) => (this._newEntityId = (e.target as HTMLInputElement).value.trim())}
            />
          </div>
          <button class="ha-btn" ?disabled=${!this._oldEntityId || this._finding} @click=${() => this._onFind()}>
            ${this._finding ? "Searching…" : "Find references"}
          </button>
          <label
            class="muted"
            style="display:inline-flex;align-items:center;gap:6px;font-size:12.5px;cursor:pointer;"
            title="Only suggest replacement entities in the same domain (binary_sensor, sensor, weather, …) as the old entity"
          >
            <input
              type="checkbox"
              .checked=${this._filterSameType}
              @change=${(e: Event) => (this._filterSameType = (e.target as HTMLInputElement).checked)}
            />
            Filter by same Entity Type
          </label>
          <!-- Old/broken entity only offers entities this page already knows are
               referenced-but-missing — picking from the full entity registry made
               no sense here, since a genuinely broken entity isn't in it. -->
          <datalist id="ha-soc-remap-old-entities">
            ${this._broken.map((b) => html`<option value=${b.entity_id}>${this._labelFor(b.entity_id)}</option>`)}
          </datalist>
          <!-- New/replacement entity picks from currently-registered entities,
               constrained to the old entity's domain when the checkbox is on. -->
          <datalist id="ha-soc-remap-new-entities">
            ${this._newEntityOptions().map(
              (e) => html`<option value=${e.entity_id}>${e.name ?? e.original_name ?? ""}</option>`
            )}
          </datalist>
        </div>

        ${report
          ? html`
              <div style="margin-top:12px;">
                ${report.total_count === 0
                  ? html`<div class="empty">No references to ${report.entity_id} found anywhere.</div>`
                  : html`
                      <p class="muted" style="font-size:12.5px;">
                        ${report.total_count} reference(s) found: ${report.editable_count} can be fixed
                        automatically by Apply${report.rewritable_count
                          ? `, ${report.rewritable_count} sit in another integration's configuration
                            and can be rewritten one location at a time`
                          : ""}, the rest need a manual look.
                      </p>
                      ${this._renderKind("automation", report.automation)}
                      ${this._renderKind("script", report.script)}
                      ${this._renderKind("scene", report.scene)}
                      ${this._renderKind("dashboard", report.dashboard)}
                      ${this._renderKind("helper", report.helper)}
                      ${this._renderKind("integration", report.integration)}
                      ${this._renderKind("storage", report.storage)}
                      ${this._renderKind("other", report.other)}
                    `}
                ${this._renderSourcesNotRead(report.sources_not_read)}
                ${this._isOwner && report.rewritable_count
                  ? html`
                      <!-- The server refuses a per-location rewrite without backup_acknowledged.
                           Apply never touches these: another integration's configuration is its own,
                           so each location is a separate, explicit decision. -->
                      <label
                        style="display:flex;align-items:flex-start;gap:8px;font-size:12.5px;margin-top:12px;cursor:pointer;"
                      >
                        <input
                          type="checkbox"
                          style="margin-top:2px;"
                          .checked=${this._entryAck}
                          @change=${(e: Event) => (this._entryAck = (e.target as HTMLInputElement).checked)}
                        />
                        <span>
                          For the next per-location Rewrite: I understand that it changes one value in
                          another integration's stored configuration, that the replacement must be an
                          enabled entity of the same domain, that a JSON record of the old and new value
                          (and nothing else from that entry) is written under
                          <code>.storage/ha_soc_remap/</code> (kept for 30 days) first, and that the
                          integration is reloaded right after.
                        </span>
                      </label>
                    `
                  : nothing}
                ${this._rewriteError
                  ? html`<p style="color:var(--error-color,#db4437);font-size:12.5px;margin-top:10px;">
                      Rewrite failed: ${this._rewriteError}
                    </p>`
                  : nothing}
                ${this._rewriteResult
                  ? html`
                      <div class="card" style="margin-top:12px;background:rgba(67,160,71,0.08);">
                        <strong>Rewritten.</strong>
                        ${this._rewriteResult.title} (${this._rewriteResult.domain}),
                        <code>${this._rewriteResult.location}</code>:
                        ${this._rewriteResult.old_entity_id} to ${this._rewriteResult.new_entity_id}.
                        ${this._rewriteResult.reload_scheduled ? "The integration is reloading." : ""}
                        <div class="muted" style="font-size:12px;margin-top:6px;">
                          Record written before the rewrite: <code>${this._rewriteResult.backup}</code>
                        </div>
                      </div>
                    `
                  : nothing}
                ${!this._isOwner
                  ? html`
                      <!-- Applying is owner-only server-side (D-23), so a non-owner
                           admin gets the Settings tab's one-line note instead of an
                           apply button that could only ever bounce off the gate. -->
                      <p class="muted" style="font-size:12.5px;margin-top:12px;">
                        Applying a remap is available to the account owner only.
                      </p>
                    `
                  : html`
                      ${report.editable_count > 0
                        ? html`
                            <!-- The server refuses the apply without backup_acknowledged, so this
                                 checkbox is the same required gate the firewall card's backup
                                 acknowledgment is, with the consequences spelled out honestly. -->
                            <label
                              style="display:flex;align-items:flex-start;gap:8px;font-size:12.5px;margin-top:12px;cursor:pointer;"
                            >
                              <input
                                type="checkbox"
                                style="margin-top:2px;"
                                .checked=${this._backupAck}
                                @change=${(e: Event) => (this._backupAck = (e.target as HTMLInputElement).checked)}
                              />
                              <span>
                                I understand that before their first rewrite,
                                <code>automations.yaml</code>, <code>scripts.yaml</code>, and
                                <code>scenes.yaml</code> are each copied aside as
                                <code>&lt;file&gt;.ha_soc-&lt;timestamp&gt;.bak</code>; that
                                storage-mode dashboards and helper entries get a JSON snapshot of
                                their previous state under <code>.storage/ha_soc_remap/</code>
                                (kept for 30 days) before being rewritten in place; that a YAML
                                file containing <code>!secret</code> or <code>!include</code> is
                                refused entirely and reported as "manual edit required"; that
                                comments and formatting in the YAML files do not survive the
                                rewrite; and that automations, scripts, and scenes reload right
                                after the write.
                              </span>
                            </label>
                          `
                        : nothing}
                      <button
                        class="ha-btn"
                        style="margin-top:12px;"
                        ?disabled=${!canApply || this._applying}
                        @click=${() => this._onApply()}
                      >
                        ${this._applying
                          ? "Applying…"
                          : `Apply remap (${report.editable_count} reference${report.editable_count === 1 ? "" : "s"})`}
                      </button>
                    `}
              </div>
            `
          : nothing}

        ${this._applyError
          ? html`<p style="color:var(--error-color,#db4437);font-size:12.5px;margin-top:10px;">
              Apply failed: ${this._applyError}
            </p>`
          : nothing}

        ${this._applyResult
          ? html`
              <div class="card" style="margin-top:12px;background:rgba(67,160,71,0.08);">
                <strong>Applied.</strong> ${Object.entries(this._applyResult.fixed)
                  .filter(([, count]) => (count ?? 0) > 0)
                  .map(([kind, count]) => `${count} ${KIND_LABELS[kind] ?? kind}`)
                  .join(", ") || "Nothing needed changing."}
                ${this._applyResult.errors.length
                  ? html`<div style="color:var(--error-color);margin-top:6px;">
                      ${this._applyResult.errors.length} error(s): ${this._applyResult.errors.join("; ")}
                    </div>`
                  : nothing}
                ${this._applyResult.backups?.length
                  ? html`<div class="muted" style="font-size:12px;margin-top:6px;">
                      Backups written before the rewrite:
                      ${this._applyResult.backups.map((path) => html`<div><code>${path}</code></div>`)}
                    </div>`
                  : nothing}
              </div>
            `
          : nothing}
      </div>
        `,
      },
      {
        id: "broken_references",
        title: "Entities referenced but not found",
        render: () => html`
      <div class="card">
        <h3>
          Entities referenced but not found (${this._filteredBroken().length}${this._brokenFilter
            ? html` of ${this._broken.length}`
            : nothing})
        </h3>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          A proactive sweep of every automation, script, scene, structured helper, other
          integration's stored configuration (config entry data and options), and known
          integration storage (Alarmo's sensors, sensor groups and automations): any entity_id
          they reference that is missing, or disabled and so has no state. In another
          integration's configuration a value counts when it parses as an entity_id of a known
          domain and does not name a service; credential fields are never read. Dashboards
          aren't swept here (there's no equivalent core-provided index to walk cheaply); use the
          search above for a specific entity_id to also cover those.
        </p>
        ${this._renderSourcesNotRead(this._sourcesNotRead)}
        ${this._brokenFilter
          ? html`
              <div class="toolbar" style="margin-bottom:8px;">
                <span class="muted" style="font-size:12px;">
                  Filtered to <code>${this._brokenFilter}</code>
                </span>
                <button class="ha-btn" @click=${() => this._onClearBrokenFilter()}>Clear filter</button>
              </div>
            `
          : nothing}
        ${this._brokenLoading
          ? html`<div class="empty">Loading…</div>`
          : this._brokenError
            ? html`
                <div style="border:1px solid var(--error-color,#db4437);border-radius:6px;padding:10px 12px;">
                  <p style="font-size:13px;margin:0 0 8px;">${this._brokenError}</p>
                  <button class="ha-btn" @click=${() => this._load()}>Retry</button>
                </div>
              `
          : !this._broken.length
            ? html`<div class="empty">Nothing found — no dangling entity references detected.</div>`
            : !this._filteredBroken().length
              ? html`<div class="empty">No broken reference matches <code>${this._brokenFilter}</code>.</div>`
              : html`
                <table>
                  <thead>
                    <tr>
                      ${sortableTh("Entity ID", "entity_id", this._brokenSort, (n) => (this._brokenSort = n))}
                      ${sortableTh("Status", "status", this._brokenSort, (n) => (this._brokenSort = n))}
                      ${sortableTh("Referenced by", "referenced_by", this._brokenSort, (n) => (this._brokenSort = n))}
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    ${sortRows(this._filteredBroken(), this._brokenSort, HaSocEntityRemapView.BROKEN_SORT).map(
                      (b) => html`
                        <tr>
                          <td>
                            <code
                              style="cursor:pointer;color:var(--primary-color);"
                              title="Select as the Old / broken entity"
                              @click=${() => this._selectOld(b.entity_id)}
                              >${b.entity_id}</code
                            >
                          </td>
                          <td>
                            <span class="tag cosmetic">${this._brokenStatus(b)}</span>
                          </td>
                          <td class="muted" style="font-size:12px;">
                            ${b.referenced_by
                              .map(
                                (r) =>
                                  `${r.name} (${r.kind}${r.location ? `: ${r.location}` : ""}${
                                    r.active === false ? ", switched off" : ""
                                  })`
                              )
                              .join(", ")}
                          </td>
                          <td>
                            <button class="ha-btn" @click=${() => this._onFixBroken(b.entity_id)}>Fix…</button>
                          </td>
                        </tr>
                      `
                    )}
                  </tbody>
                </table>
              `}
      </div>
        `,
      },
      {
        id: "disable_precheck",
        title: "Check before disabling",
        render: () => html`
      <div class="card">
        <h3>Check before disabling</h3>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          Disabling an entity, or a bulk disable, leaves every reference to it pointing at an
          entity with no state. Paste the entity_ids you plan to disable (comma, space or
          newline separated, up to 500) to see what still uses each one, across everything the
          search above covers, dashboards, other integrations' configuration and Alarmo
          included. Nothing is changed. Scripts can call
          <code>ha_soc/entity_remap/disable_precheck</code> for the same answer.
        </p>
        <textarea
          style="width:100%;min-height:64px;font-family:monospace;font-size:12px;"
          placeholder="binary_sensor.front_door, sensor.old_outdoor_temperature"
          .value=${this._precheckInput}
          @input=${(e: Event) => (this._precheckInput = (e.target as HTMLTextAreaElement).value)}
        ></textarea>
        <div class="toolbar" style="margin-top:8px;">
          <button
            class="ha-btn"
            ?disabled=${this._prechecking || !this._precheckInput.trim()}
            @click=${() => this._onPrecheck()}
          >
            ${this._prechecking ? "Checking…" : "Check references"}
          </button>
        </div>
        ${this._precheckError
          ? html`<p style="color:var(--error-color,#db4437);font-size:12.5px;">${this._precheckError}</p>`
          : nothing}
        ${this._precheck
          ? html`
              <p class="muted" style="font-size:12.5px;">
                ${this._precheck.referenced_count} of ${this._precheck.entities.length} still referenced.
              </p>
              ${this._renderSourcesNotRead(this._precheck.sources_not_read)}
              <table>
                <thead>
                  <tr><th>Entity ID</th><th>Registry</th><th>Still used by</th></tr>
                </thead>
                <tbody>
                  ${this._precheck.entities.map(
                    (entity) => html`
                      <tr>
                        <td><code>${entity.entity_id}</code></td>
                        <td class="muted" style="font-size:12px;">
                          ${entity.registry_status.replace(/_/g, " ")}${entity.disabled_by
                            ? ` (by ${entity.disabled_by})`
                            : ""}
                        </td>
                        <td style="font-size:12px;">
                          ${entity.referenced
                            ? html`
                                <span class="tag cosmetic">still referenced</span>
                                <div class="muted" style="margin-top:4px;">${entity.warning}</div>
                              `
                            : html`<span class="tag enforced">no references found</span>`}
                        </td>
                      </tr>
                    `
                  )}
                </tbody>
              </table>
            `
          : nothing}
      </div>
        `,
      },
    ];
    return this._renderSections(sections);
  }
}
