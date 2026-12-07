import { html, nothing } from "lit";
import { customElement, state } from "lit/decorators.js";
import { sharedStyles } from "../styles";
import { HaSocCustomizableView } from "../customizable-view";
import type { LayoutSection } from "../customize";
import { SortState, sortRows, sortableTh } from "../sortable";
import {
  IntegrationSecurityOverview,
  IntegrationSecurityRow,
  IntegrationTier,
  ContainerResourceOverview,
  ContainerResource,
  WatchdogAction,
  WatchdogStatus,
  fetchIntegrationSecurity,
  refreshIntegrationSecurity,
  fetchContainerResources,
  fetchWatchdogStatus,
  setWatchdog,
  HacsStatus,
  HacsRepositoryRow,
  HacsOwnerSummary,
  HacsRefreshResult,
  HacsUpdateResult,
  HacsEnableResult,
  fetchHacsStatus,
  hacsRefreshAll,
  hacsUpdateAll,
  hacsSetOwners,
  hacsEnableUpdateEntities,
  subscribeTopic,
  fetchAccessInfo,
  CrashForensicsStatus,
  CrashBundle,
  fetchCrashForensicsStatus,
  fetchCrashBundleFile,
  crashForensicsCollectNow,
  sendTerminalExportEvent,
  CRASH_BUNDLE_FILES,
} from "../data/ha-soc-ws";
import { sha256Hex, byteLength, lineCount, copyText, downloadText, utcStamp } from "../data/export-helpers";

const TIER_LABEL: Record<IntegrationTier, string> = {
  core: "Core",
  hacs: "HACS",
  custom: "Custom",
};
// Provenance tone: core is strongest-known, custom (unmanaged) weakest-known.
const TIER_TONE: Record<IntegrationTier, string> = {
  core: "good",
  hacs: "medium",
  custom: "high",
};
// Ascending goes strongest-known to weakest-known provenance, matching the tier pills.
const TIER_RANK: Record<IntegrationTier, number> = {
  core: 0,
  hacs: 1,
  custom: 2,
};

const FLAG_LABEL: Record<string, string> = {
  custom_repo: "Custom repo",
  custom_source_list: "Custom source-list",
};

const PAGE_SIZE = 25;

@customElement("ha-soc-integration-security-view")
export class HaSocIntegrationSecurityView extends HaSocCustomizableView {
  protected get viewId() {
    return "integration_security";
  }

  static styles = sharedStyles;

  @state() private _overview: IntegrationSecurityOverview | null = null;
  @state() private _loading = true;
  // Non-null when the load failed; otherwise the page would stick on "Loading integrations...".
  @state() private _error: string | null = null;
  @state() private _refreshing = false;
  @state() private _search = "";
  @state() private _tierFilter = "all";
  @state() private _limit = PAGE_SIZE;
  @state() private _intSort: SortState | null = null;
  @state() private _containerSort: SortState | null = null;
  @state() private _containers: ContainerResourceOverview | null = null;
  @state() private _containersLoading = true;
  @state() private _watchdog: WatchdogStatus | null = null;
  @state() private _editSlug: string | null = null;
  @state() private _wdError: string | null = null;
  @state() private _hacs: HacsStatus | null = null;
  @state() private _hacsBusy: "refresh" | "update" | "enable" | null = null;
  @state() private _hacsError: string | null = null;
  @state() private _hacsRefresh: HacsRefreshResult | null = null;
  @state() private _hacsUpdate: HacsUpdateResult | null = null;
  @state() private _hacsEnable: HacsEnableResult | null = null;
  // Repository id of a per-row Install or Refresh in flight.
  @state() private _hacsRowBusy: string | null = null;
  private _hacsReloadTimer: number | null = null;
  @state() private _hacsSort: SortState | null = null;
  @state() private _hacsCategoryFilter = "all";
  // Selected owners; empty means "no filter, all owners". Seeded from
  // status.owner_filter on the first load and persisted server-side on change.
  @state() private _hacsOwnerFilter: string[] = [];
  private _hacsOwnersSeeded = false;
  private _hacsUnsub: (() => Promise<void>) | null = null;
  @state() private _isOwner = false;
  @state() private _crash: CrashForensicsStatus | null = null;
  @state() private _crashLoading = true;
  @state() private _crashError: string | null = null;
  @state() private _crashExpanded: string | null = null;
  @state() private _crashFiles: Record<string, string> = {};
  @state() private _crashFileError: string | null = null;
  @state() private _crashCollecting = false;
  @state() private _crashCollectResult: CrashBundle | null = null;
  @state() private _crashFeedback: string | null = null;

  connectedCallback(): void {
    super.connectedCallback();
    this._load();
    this._loadContainers();
    this._loadWatchdog();
    this._loadHacs();
    this._loadCrash();
    fetchAccessInfo(this.hass)
      .then((access) => {
        this._isOwner = !!access.is_owner;
      })
      .catch(() => {
        this._isOwner = false;
      });
    subscribeTopic(this.hass, "hacs", () => {
      this._loadHacs();
    }).then((unsub) => {
      this._hacsUnsub = unsub;
    });
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    void this._hacsUnsub?.();
    this._hacsUnsub = null;
    if (this._hacsReloadTimer !== null) {
      window.clearTimeout(this._hacsReloadTimer);
      this._hacsReloadTimer = null;
    }
  }

  private get _hacsLabel(): string {
    return this._hacs?.label ?? "HACS";
  }

  private async _loadHacs() {
    try {
      this._hacs = await fetchHacsStatus(this.hass);
      if (!this._hacsOwnersSeeded) {
        // Owners are compared lowercased on both sides: GitHub owners are
        // case-insensitive, and a mixed-case chip used to hide every row.
        this._hacsOwnerFilter = this._hacs.owner_filter.map((o) => o.toLowerCase());
        this._hacsOwnersSeeded = true;
      }
    } catch (err: any) {
      this._hacs = null;
      this._hacsError = err?.message ?? String(err);
    }
  }

  private async _toggleHacsOwner(owner: string) {
    const key = owner.toLowerCase();
    const next = this._hacsOwnerFilter.includes(key)
      ? this._hacsOwnerFilter.filter((o) => o !== key)
      : [...this._hacsOwnerFilter, key];
    this._hacsOwnerFilter = next;
    try {
      this._hacs = await hacsSetOwners(this.hass, next);
    } catch (err: any) {
      this._hacsError = err?.message ?? String(err);
    }
  }

  // The rows on screen, sent as exact repository ids whenever any filter
  // (owner or category) narrows the list, so the backend acts on what the
  // user sees and confirmed rather than re-deriving it from owners alone.
  private _hacsScopeIds(rows: HacsRepositoryRow[]): string[] | undefined {
    const filtered = this._hacsOwnerFilter.length > 0 || this._hacsCategoryFilter !== "all";
    return filtered ? rows.map((r) => r.id) : undefined;
  }

  private async _hacsRefreshAll() {
    const repositoryIds = this._hacsScopeIds(this._filteredHacs());
    if (repositoryIds && !repositoryIds.length) return;
    this._hacsBusy = "refresh";
    this._hacsError = null;
    this._hacsRefresh = null;
    try {
      this._hacsRefresh = await hacsRefreshAll(this.hass, { repositoryIds });
      await this._loadHacs();
    } catch (err: any) {
      this._hacsError = err?.message ?? String(err);
    } finally {
      this._hacsBusy = null;
    }
  }

  private async _hacsInstall(rows: HacsRepositoryRow[]) {
    const ready = rows.filter((r) => r.pending_update && !r.blocked_reason);
    const blocked = rows.filter((r) => r.pending_update && r.blocked_reason);
    if (!ready.length) return;
    const names = ready.map((r) => `${r.full_name} (${r.installed_version ?? "?"} \u2192 ${r.available_version ?? "?"})`);
    const skippedNote = blocked.length
      ? `\n\nSkipped, update entity not usable: ${blocked.map((r) => r.full_name).join(", ")}`
      : "";
    const ok = window.confirm(
      `Install ${ready.length} ${this._hacsLabel} update(s) now?\n\n${names.join("\n")}${skippedNote}\n\nIntegrations take effect after a Home Assistant restart. This is audited.`
    );
    if (!ok) return;
    this._hacsBusy = "update";
    this._hacsRowBusy = ready.length === 1 ? ready[0].id : null;
    this._hacsError = null;
    this._hacsUpdate = null;
    try {
      this._hacsUpdate = await hacsUpdateAll(this.hass, { repositoryIds: ready.map((r) => r.id) });
      await this._loadHacs();
      await this._load();
    } catch (err: any) {
      this._hacsError = err?.message ?? String(err);
    } finally {
      this._hacsBusy = null;
      this._hacsRowBusy = null;
    }
  }

  private async _hacsUpdateAll() {
    await this._hacsInstall(this._filteredHacs());
  }

  private async _hacsRefreshOne(row: HacsRepositoryRow) {
    this._hacsBusy = "refresh";
    this._hacsRowBusy = row.id;
    this._hacsError = null;
    this._hacsRefresh = null;
    try {
      this._hacsRefresh = await hacsRefreshAll(this.hass, { repositoryIds: [row.id] });
      await this._loadHacs();
    } catch (err: any) {
      this._hacsError = err?.message ?? String(err);
    } finally {
      this._hacsBusy = null;
      this._hacsRowBusy = null;
    }
  }

  // Clears disabled_by on the disabled update entities, the same registry
  // write as Settings > Entities > Enable. Core reloads the Marketplace about
  // 30 seconds later; only then do the entities have a state, so the list is
  // re-read after that delay.
  private async _hacsEnableEntities() {
    const count = this._hacs?.disabled_entities ?? 0;
    if (!count) return;
    const ok = window.confirm(
      `Enable ${count} disabled ${this._hacsLabel} update entit${count === 1 ? "y" : "ies"}?\n\n` +
        `Without an enabled update entity an install cannot run. Home Assistant reloads the ` +
        `${this._hacsLabel} about 30 seconds after this change. This is audited.`
    );
    if (!ok) return;
    this._hacsBusy = "enable";
    this._hacsError = null;
    this._hacsEnable = null;
    try {
      this._hacsEnable = await hacsEnableUpdateEntities(this.hass);
      const delay = (this._hacsEnable.reload_after_seconds + 5) * 1000;
      if (this._hacsReloadTimer !== null) window.clearTimeout(this._hacsReloadTimer);
      this._hacsReloadTimer = window.setTimeout(() => {
        this._hacsReloadTimer = null;
        this._loadHacs();
      }, delay);
      await this._loadHacs();
    } catch (err: any) {
      this._hacsError = err?.message ?? String(err);
    } finally {
      this._hacsBusy = null;
    }
  }

  private async _loadWatchdog() {
    try {
      this._watchdog = await fetchWatchdogStatus(this.hass);
    } catch {
      this._watchdog = null;
    }
  }

  private async _loadCrash() {
    this._crashLoading = true;
    try {
      this._crash = await fetchCrashForensicsStatus(this.hass);
      this._crashError = null;
    } catch (err: any) {
      this._crash = null;
      this._crashError = err?.message ?? String(err);
    } finally {
      this._crashLoading = false;
    }
  }

  private _toggleCrashRow(id: string) {
    this._crashExpanded = this._crashExpanded === id ? null : id;
  }

  private async _viewCrashFile(bundleId: string, file: string) {
    const key = `${bundleId}/${file}`;
    this._crashFileError = null;
    try {
      const content = await fetchCrashBundleFile(this.hass, bundleId, file);
      this._crashFiles = { ...this._crashFiles, [key]: content };
    } catch (err: any) {
      this._crashFileError = err?.message ?? String(err);
    }
  }

  private async _exportCrashFile(bundleId: string, file: string, mode: "copy" | "download") {
    const key = `${bundleId}/${file}`;
    let text = this._crashFiles[key];
    this._crashFileError = null;
    try {
      if (text === undefined) {
        text = await fetchCrashBundleFile(this.hass, bundleId, file);
        this._crashFiles = { ...this._crashFiles, [key]: text };
      }
      const lines = lineCount(text);
      const bytes = byteLength(text);
      if (mode === "copy") await copyText(text);
      else downloadText(text, `${bundleId}-${file}-${utcStamp()}.txt`);
      const sha256 = await sha256Hex(text);
      await sendTerminalExportEvent(
        this.hass,
        mode === "copy" ? "copy_forensics" : "download_forensics",
        lines,
        bytes,
        sha256
      );
      this._crashFeedback = `${mode === "copy" ? "Copied" : "Downloaded"} ${file} (${lines} line(s))`;
    } catch (err: any) {
      this._crashFileError = err?.message ?? String(err);
    }
  }

  private async _crashCollectNow() {
    const ok = window.confirm(
      "Run a crash-forensics collection now, as a dry run against the CURRENT boot?\n\n" +
        "This calls the same Supervisor endpoints a real unclean-stop collection uses, " +
        "writes a bundle, and is audited. It does not affect a real crash detection."
    );
    if (!ok) return;
    this._crashCollecting = true;
    this._crashError = null;
    this._crashCollectResult = null;
    try {
      const result = await crashForensicsCollectNow(this.hass);
      const bundle = (result as any)?.bundle;
      this._crashCollectResult = bundle
        ? {
            id: bundle.bundle_id,
            ts: bundle.heartbeat?.ts ?? null,
            classification: bundle.classification ?? null,
            gap_seconds: bundle.gap_seconds ?? null,
            suspects: bundle.suspects ?? [],
            size_bytes: 0,
            path: "",
          }
        : null;
      await this._loadCrash();
    } catch (err: any) {
      this._crashError = err?.message ?? String(err);
    } finally {
      this._crashCollecting = false;
    }
  }

  // Owner-gated server-side; surface the rejection as a message.
  private async _setWatchdog(changes: Parameters<typeof setWatchdog>[1]) {
    this._wdError = null;
    try {
      this._watchdog = await setWatchdog(this.hass, changes);
    } catch (e) {
      this._wdError =
        e && typeof e === "object" && "code" in (e as Record<string, unknown>) && (e as { code: string }).code === "unauthorized"
          ? "Watchdog and cap configuration are available to the account owner only."
          : `Could not save: ${e instanceof Error ? e.message : JSON.stringify(e)}`;
    }
  }

  private async _load() {
    this._loading = true;
    this._error = null;
    try {
      this._overview = await fetchIntegrationSecurity(this.hass);
    } catch (err: any) {
      this._error = err?.message ?? String(err);
    } finally {
      this._loading = false;
    }
  }

  private async _loadContainers() {
    this._containersLoading = true;
    try {
      this._containers = await fetchContainerResources(this.hass);
    } catch {
      this._containers = null;
    } finally {
      this._containersLoading = false;
    }
  }

  private async _onRefresh() {
    this._refreshing = true;
    try {
      await refreshIntegrationSecurity(this.hass);
      await this._load();
    } finally {
      this._refreshing = false;
    }
  }

  // Accessors for sortRows; nulls sink to the bottom per the shared helper.
  private static readonly INTEGRATION_SORT: Record<string, (r: IntegrationSecurityRow) => unknown> = {
    name: (r) => r.name,
    tier: (r) => TIER_RANK[r.tier],
    quality: (r) => r.quality_scale,
    license: (r) => r.license_present,
    scanner: (r) => r.scanner_findings,
    signed: (r) => r.github?.commit_verified ?? null,
    // Release composite: tagged release (0), branch-HEAD (1), archived (2); unknown sinks.
    release: (r) => {
      const g = r.github;
      if (!g) return null;
      if (g.archived) return 2;
      if (g.has_release === null) return null;
      return g.has_release ? 0 : 1;
    },
    stars: (r) => r.github?.stars ?? null,
    // ISO 8601 timestamps compare correctly as strings.
    pushed: (r) => r.github?.pushed_at ?? null,
  };

  private _filtered(): IntegrationSecurityRow[] {
    const rows = this._overview?.integrations ?? [];
    const q = this._search.trim().toLowerCase();
    const filtered = rows
      .filter((r) => this._tierFilter === "all" || r.tier === this._tierFilter)
      .filter((r) => !q || r.name.toLowerCase().includes(q) || r.domain.toLowerCase().includes(q));
    // Name-ascending is the default until a header is clicked.
    if (!this._intSort) return filtered.sort((a, b) => a.name.localeCompare(b.name));
    return sortRows(filtered, this._intSort, HaSocIntegrationSecurityView.INTEGRATION_SORT);
  }

  render() {
    if (this._loading) return html`<div class="empty">Loading integrations…</div>`;
    if (this._error || !this._overview) {
      return html`
        <div class="card" style="border:1px solid var(--error-color,#db4437);">
          <h3>Could not load Integration Security</h3>
          <p style="font-size:13px;">${this._error ?? "The server returned no data."}</p>
          <button class="ha-btn" @click=${() => this._load()}>Retry</button>
        </div>
      `;
    }
    const o = this._overview;
    const filtered = this._filtered();
    const shown = filtered.slice(0, this._limit);
    const s = this._intSort;
    // A new sort re-ranks the whole filtered set, so pagination resets to page one.
    const on = (next: SortState) => {
      this._intSort = next;
      this._limit = PAGE_SIZE;
    };

    const sections: LayoutSection[] = [
      {
        id: "integration_security",
        title: "Integration Security",
        hideable: false,
        render: () => html`
      <div class="card">
        <h3>Integration Security</h3>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          <span class="tag cosmetic">provenance, not safety</span> This measures how much is
          known about where each integration's code came from and how it's maintained — it
          is <strong>not</strong> a verdict that the code is safe to run. Home Assistant
          runs integrations in-process with no sandbox; a high-provenance integration can
          still do anything a low-provenance one can.
        </p>

        <div class="toolbar" style="margin-top:12px;">
          <div class="pill" style="--tone-unused:0">
            <span class="dot" style="background:var(--success-color,#43a047);"></span>
            Core ${o.tier_counts.core}
          </div>
          <div class="pill">
            <span class="dot" style="background:var(--warning-color,#ffa600);"></span>
            HACS ${o.tier_counts.hacs}
          </div>
          <div class="pill">
            <span class="dot" style="background:var(--error-color,#db4437);"></span>
            Custom ${o.tier_counts.custom}
          </div>
          <span class="spacer"></span>
          <button class="ha-btn" ?disabled=${this._refreshing || !o.github_configured} @click=${this._onRefresh}>
            ${this._refreshing ? "Refreshing…" : "Refresh GitHub signals"}
          </button>
        </div>

        ${!o.github_configured
          ? html`<p class="muted" style="font-size:12px;margin:0 0 4px;">
              GitHub-derived signals are <strong>not collected</strong> — set a GitHub token
              in the owner-only Settings tab to enable them.
            </p>`
          : o.refreshed_at
            ? html`<p class="muted" style="font-size:12px;margin:0 0 4px;">
                GitHub signals last refreshed ${new Date(o.refreshed_at).toLocaleString()}.
              </p>`
            : nothing}
        ${o.hacs_installed && !o.hacs_source_introspectable
          ? html`<p class="muted" style="font-size:12px;margin:0;">
              HACS is installed but its per-repository source (default store vs. custom
              repo) isn't readable here, so HACS-managed content is shown as
              <em>Custom</em> and source flags are unverified.
            </p>`
          : nothing}
      </div>

      <div class="card">
        <div class="toolbar">
          <input
            type="text"
            placeholder="Search integrations…"
            .value=${this._search}
            @input=${(e: Event) => {
              this._search = (e.target as HTMLInputElement).value;
              this._limit = PAGE_SIZE;
            }}
            style="flex:1 1 220px;"
          />
          <select
            .value=${this._tierFilter}
            @change=${(e: Event) => {
              this._tierFilter = (e.target as HTMLSelectElement).value;
              this._limit = PAGE_SIZE;
            }}
          >
            <option value="all">All tiers</option>
            <option value="core">Core</option>
            <option value="hacs">HACS</option>
            <option value="custom">Custom</option>
          </select>
        </div>

        ${!filtered.length
          ? html`<div class="empty">No integrations match.</div>`
          : html`
              <div style="overflow-x:auto;">
                <table>
                  <thead>
                    <tr>
                      ${sortableTh("Integration", "name", s, on)}
                      ${sortableTh("Source", "tier", s, on)}
                      ${sortableTh("Quality", "quality", s, on)}
                      ${sortableTh("License", "license", s, on)}
                      ${sortableTh("Scanner", "scanner", s, on)}
                      ${sortableTh("Signed", "signed", s, on)}
                      ${sortableTh("Release", "release", s, on)}
                      ${sortableTh("Stars", "stars", s, on)}
                      ${sortableTh("Last push", "pushed", s, on)}
                    </tr>
                  </thead>
                  <tbody>
                    ${shown.map((r) => this._renderRow(r))}
                  </tbody>
                </table>
              </div>
              ${filtered.length > this._limit
                ? html`
                    <div class="toolbar" style="justify-content:center;margin-top:12px;">
                      <button class="ha-btn" @click=${() => (this._limit += PAGE_SIZE)}>
                        Show more (${filtered.length - this._limit} more)
                      </button>
                    </div>
                  `
                : nothing}
              <p class="muted" style="font-size:11.5px;margin-top:8px;">
                Showing ${Math.min(this._limit, filtered.length)} of ${filtered.length}.
              </p>
            `}
      </div>
        `,
      },
      { id: "hacs_updates", title: `${this._hacsLabel} Updates`, render: () => this._renderHacs() },
      { id: "container_resources", title: "Container Resource Usage", render: () => this._renderContainers() },
      { id: "crash_forensics", title: "Crash Forensics", render: () => this._renderCrashForensics() },
    ];
    return this._renderSections(sections);
  }

  private _notCollected() {
    return html`<span class="muted" title="No GitHub token, or no repo URL discovered">—</span>`;
  }

  private _fmtBytes(n: number | null): string {
    if (n == null) return "—";
    if (n < 1024) return `${n} B`;
    const units = ["KB", "MB", "GB", "TB"];
    let v = n / 1024;
    let i = 0;
    while (v >= 1024 && i < units.length - 1) {
      v /= 1024;
      i++;
    }
    return `${v.toFixed(v >= 100 ? 0 : 1)} ${units[i]}`;
  }

  private _pctCell(pct: number | null, flagged: boolean) {
    if (pct == null) return html`<span class="muted">—</span>`;
    const color = flagged ? "var(--status-critical)" : pct >= 60 ? "var(--status-warning)" : "inherit";
    return html`<span style="font-weight:600;color:${color};font-variant-numeric:tabular-nums;"
      >${pct.toFixed(1)}%</span
    >`;
  }

  // The backend pre-sorts suspicious containers first; a null sort state keeps that order.
  private static readonly CONTAINER_SORT: Record<string, (r: ContainerResource) => unknown> = {
    name: (r) => r.name,
    // Mirrors the State cell: Core and Supervisor read "running", a stopped add-on "stopped".
    state: (r) => (r.state === "started" || r.kind !== "addon" ? "running" : (r.state ?? "stopped")),
    cpu: (r) => r.cpu_percent,
    memory: (r) => r.memory_percent,
    usage: (r) => r.memory_usage,
    // Net and Disk sort by combined throughput; neither direction reported sinks as unknown.
    net: (r) => (r.network_rx == null && r.network_tx == null ? null : (r.network_rx ?? 0) + (r.network_tx ?? 0)),
    disk: (r) => (r.blk_read == null && r.blk_write == null ? null : (r.blk_read ?? 0) + (r.blk_write ?? 0)),
    flags: (r) => r.flags.length,
  };

  // Accessors for the HACS Updates table's sortRows; nulls sink to the bottom
  // per the shared helper.
  private static readonly HACS_SORT: Record<string, (r: HacsRepositoryRow) => unknown> = {
    name: (r) => r.full_name,
    category: (r) => r.category,
    installed: (r) => r.installed_version,
    available: (r) => r.available_version,
    author: (r) => (r.authors.length ? r.authors.join(", ") : null),
    // ISO 8601 timestamps compare correctly as strings.
    updated: (r) => r.last_updated,
  };

  private _filteredHacs(): HacsRepositoryRow[] {
    const rows = this._hacs?.repositories ?? [];
    const owners = this._hacsOwnerFilter;
    const filtered = rows
      .filter((r) => this._hacsCategoryFilter === "all" || r.category === this._hacsCategoryFilter)
      .filter((r) => !owners.length || owners.includes(r.owner.toLowerCase()));
    if (!this._hacsSort) return filtered;
    return sortRows(filtered, this._hacsSort, HaSocIntegrationSecurityView.HACS_SORT);
  }

  // Force HACS to re-check every downloaded repository now and install what is
  // pending, instead of waiting for its own schedule and clicking through each
  // update entity. Reads are for everyone on the panel; the two actions are
  // owner-only server-side and audited.
  private _renderHacs() {
    const h = this._hacs;
    const filteredHacs = this._filteredHacs();
    const pending = filteredHacs.filter((r) => r.pending_update && !r.blocked_reason);
    const filterActive = this._hacsOwnerFilter.length > 0 || this._hacsCategoryFilter !== "all";
    const busy = this._hacsBusy !== null || Boolean(h?.refresh_in_progress) || Boolean(h?.update_in_progress);
    const label = this._hacsLabel;
    const owner = this._isOwner;
    const ownerTitle = owner ? "" : "Owner only: installs and refreshes run with the owner's rights and are audited.";
    const fmt = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : "never");
    const daysAgo = (iso: string | null) => {
      if (!iso) return "—";
      const t = new Date(iso).getTime();
      if (Number.isNaN(t)) return "—";
      const days = Math.floor((Date.now() - t) / 86400000);
      if (days < 0) return "—";
      if (days === 0) return "today";
      return `${days} day${days === 1 ? "" : "s"} ago`;
    };
    const categories = h
      ? Array.from(new Set(h.repositories.map((r) => r.category))).sort()
      : [];
    const owners: HacsOwnerSummary[] = h?.owners ?? [];
    const hs = this._hacsSort;
    const onHacs = (next: SortState) => {
      this._hacsSort = next;
    };
    const refreshLabel = () => {
      if (h?.refresh_in_progress) {
        const failedPart = h.refresh_failed ? `, ${h.refresh_failed} failed` : "";
        return `Refreshing ${h.refresh_done} / ${h.refresh_total}${failedPart}`;
      }
      if (this._hacsBusy === "refresh" && !this._hacsRowBusy) return "Refreshing…";
      return filterActive
        ? `Refresh selected (${filteredHacs.length})`
        : `Refresh all (${h?.repositories.length ?? 0})`;
    };
    return html`
      <div class="card">
        <h3>${label} Updates</h3>
        <p class="muted" style="margin-top:-4px;font-size:12.5px;">
          The ${label} re-checks each repository on its own schedule. Refresh forces that check,
          bounded to a few repositories at a time; Install runs the same update as clicking each
          update entity, then confirms the installed version changed. Both are owner-only and
          audited, and act on the rows shown (owner and category filters apply).
        </p>
        ${this._hacsError ? html`<div class="alert">${this._hacsError}</div>` : nothing}
        ${!h
          ? this._hacsError
            ? html`<p class="muted">Could not read the ${label} state. <button class="ha-btn" @click=${() => { this._hacsError = null; this._loadHacs(); }}>Retry</button></p>`
            : html`<p class="muted">Loading ${label} state…</p>`
          : !h.available
            ? html`<p class="muted">${h.reason ?? `${label} is not available.`}</p>`
            : html`
                ${h.disabled_entities > 0
                  ? html`<div class="alert">
                      ${h.disabled_entities} ${label} update entit${h.disabled_entities === 1 ? "y is" : "ies are"} disabled.
                      A disabled update entity has no state, so its repository cannot be installed from here
                      or from Settings. ${label === "Marketplace"
                        ? "The Marketplace migration from HACS kept these entities disabled."
                        : ""}
                      <button
                        class="ha-btn"
                        style="margin-left:8px;"
                        ?disabled=${busy || !owner}
                        title=${ownerTitle}
                        @click=${() => this._hacsEnableEntities()}
                      >
                        ${this._hacsBusy === "enable" ? "Enabling…" : "Enable update entities"}
                      </button>
                    </div>`
                  : nothing}
                ${this._hacsEnable
                  ? html`<p class="muted" style="font-size:12px;">
                      Enabled ${this._hacsEnable.count} update entit${this._hacsEnable.count === 1 ? "y" : "ies"}.
                      Home Assistant reloads the ${label} in about ${this._hacsEnable.reload_after_seconds} seconds;
                      this list refreshes after that.
                    </p>`
                  : nothing}
                ${h.update_in_progress
                  ? html`<p class="muted" style="font-size:12px;">
                      Installing ${Math.min(h.update_done + 1, h.update_total)} of ${h.update_total}${h.update_current ? html`: <span class="mono">${h.update_current}</span>` : nothing}
                    </p>`
                  : nothing}
                ${owners.length
                  ? html`
                      <div class="toolbar" style="flex-wrap:wrap;gap:6px;margin-bottom:8px;">
                        ${owners.map((o) => {
                          const active = this._hacsOwnerFilter.includes(o.owner.toLowerCase());
                          return html`
                            <button
                              class="ha-btn ${active ? "ha-btn-active" : ""}"
                              style="font-size:12px;padding:2px 10px;"
                              ?disabled=${busy || !owner}
                              title=${owner ? "" : "Owner only: the owner filter is stored server-side."}
                              @click=${() => this._toggleHacsOwner(o.owner)}
                            >
                              ${o.owner} (${o.count}, ${o.pending} pending)
                            </button>
                          `;
                        })}
                      </div>
                    `
                  : nothing}
                <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:8px;">
                  <button class="ha-btn" ?disabled=${busy || !owner} title=${ownerTitle} @click=${() => this._hacsRefreshAll()}>
                    ${refreshLabel()}
                  </button>
                  <button class="ha-btn" ?disabled=${busy || !owner || !pending.length} title=${ownerTitle} @click=${() => this._hacsUpdateAll()}>
                    ${this._hacsBusy === "update" && !this._hacsRowBusy ? "Installing…" : `Install ${pending.length} pending`}
                  </button>
                  <span class="muted" style="font-size:12px;">
                    Last refresh ${fmt(h.last_refresh)} · last install ${fmt(h.last_update)}
                  </span>
                </div>
                ${this._hacsRefresh
                  ? html`<p class="muted" style="font-size:12px;">
                      Refreshed ${this._hacsRefresh.refreshed.length}${this._hacsRefresh.failed.length ? `, ${this._hacsRefresh.failed.length} failed` : ""};
                      ${this._hacsRefresh.pending_after.length} update(s) pending.
                    </p>`
                  : nothing}
                ${this._hacsUpdate
                  ? html`<p class="muted" style="font-size:12px;">
                      Installed ${this._hacsUpdate.installed.length}${this._hacsUpdate.failed.length ? `, ${this._hacsUpdate.failed.length} failed` : ""}${this._hacsUpdate.skipped.length ? `, ${this._hacsUpdate.skipped.length} skipped` : ""}.
                      ${this._hacsUpdate.restart_needed ? html`<strong>Restart Home Assistant to load the new integration code.</strong>` : nothing}
                    </p>`
                  : nothing}
                ${this._hacsUpdate?.failed.length
                  ? html`<ul class="muted" style="font-size:12px;">${this._hacsUpdate.failed.map((f) => html`<li>${f.full_name}: ${f.error}</li>`)}</ul>`
                  : nothing}
                ${this._hacsUpdate?.skipped.length
                  ? html`<ul class="muted" style="font-size:12px;">${this._hacsUpdate.skipped.map((f) => html`<li>${f.full_name}: skipped, ${f.reason}</li>`)}</ul>`
                  : nothing}
                <div class="toolbar">
                  <select
                    .value=${this._hacsCategoryFilter}
                    @change=${(e: Event) => {
                      this._hacsCategoryFilter = (e.target as HTMLSelectElement).value;
                    }}
                  >
                    <option value="all">All categories</option>
                    ${categories.map((c) => html`<option value=${c}>${c}</option>`)}
                  </select>
                </div>
                <div class="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        ${sortableTh("Repository", "name", hs, onHacs)}
                        ${sortableTh("Category", "category", hs, onHacs)}
                        ${sortableTh("Installed", "installed", hs, onHacs)}
                        ${sortableTh("Available", "available", hs, onHacs)}
                        ${sortableTh("Author", "author", hs, onHacs)}
                        ${sortableTh("Released", "updated", hs, onHacs)}
                        <th>State</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody>
                      ${filteredHacs.map(
                        (r) => html`
                          <tr>
                            <td class="mono">${r.full_name}</td>
                            <td>${r.category}</td>
                            <td class="mono">${r.installed_version ?? "\u2014"}</td>
                            <td class="mono">${r.available_version ?? "\u2014"}</td>
                            <td>${r.authors.length ? r.authors.join(", ") : "\u2014"}</td>
                            <td class="muted" style="font-size:11.5px;" title=${r.last_updated ?? ""}>
                              ${daysAgo(r.last_updated)}
                            </td>
                            <td>
                              ${r.in_progress
                                ? html`<span class="pill medium"><span class="dot"></span>installing</span>`
                                : r.pending_update
                                  ? html`<span class="pill medium"><span class="dot"></span>update pending</span>`
                                  : html`<span class="pill good"><span class="dot"></span>current</span>`}
                              ${r.blocked_reason
                                ? html`<div class="muted" style="font-size:11px;" title=${r.entity_id ?? ""}>${r.blocked_reason}</div>`
                                : nothing}
                            </td>
                            <td style="white-space:nowrap;">
                              <button
                                class="ha-btn"
                                style="font-size:12px;padding:2px 8px;"
                                ?disabled=${busy || !owner}
                                title=${ownerTitle || "Re-check this repository for a new release now"}
                                @click=${() => this._hacsRefreshOne(r)}
                              >
                                ${this._hacsRowBusy === r.id && this._hacsBusy === "refresh" ? "…" : "Refresh"}
                              </button>
                              ${r.pending_update
                                ? html`<button
                                    class="ha-btn"
                                    style="font-size:12px;padding:2px 8px;"
                                    ?disabled=${busy || !owner || Boolean(r.blocked_reason)}
                                    title=${r.blocked_reason ? `Cannot install: ${r.blocked_reason}` : ownerTitle}
                                    @click=${() => this._hacsInstall([r])}
                                  >
                                    ${this._hacsRowBusy === r.id && this._hacsBusy === "update" ? "Installing…" : "Install"}
                                  </button>`
                                : nothing}
                            </td>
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

  private _renderContainers() {
    const c = this._containers;
    const cs = this._containerSort;
    const onC = (next: SortState) => (this._containerSort = next);
    return html`
      <div class="card">
        <div class="toolbar">
          <h3 style="margin:0;flex:1;">Container Resource Usage</h3>
          <button class="ha-btn" ?disabled=${this._containersLoading} @click=${() => this._loadContainers()}>
            ${this._containersLoading ? "Refreshing…" : "Refresh"}
          </button>
        </div>
        <p class="muted" style="margin-top:-4px;font-size:12.5px;">
          Live per-container CPU and memory for every add-on plus Home Assistant Core and
          the Supervisor. A container sitting near its <strong>memory limit</strong> (or
          pinning CPU) is the usual signal for the one that's OOM-killing / restart-looping
          and dragging the host down — those float to the top and are flagged.
        </p>
        ${this._renderWatchdogBar()}
        ${this._containersLoading && !c
          ? html`<div class="empty">Loading container stats…</div>`
          : !c || !c.available
            ? html`<div class="empty">
                ${c?.reason === "not_supervisor"
                  ? "Per-container stats need a Supervisor-based install (Home Assistant OS or Supervised). This install doesn't run under Supervisor, so there are no add-on containers to measure."
                  : "Container stats aren't available right now."}
              </div>`
            : !c.containers.length
              ? html`<div class="empty">No containers reported.</div>`
              : html`
                  <div style="overflow-x:auto;">
                    <table>
                      <thead>
                        <tr>
                          ${sortableTh("Container", "name", cs, onC)}
                          ${sortableTh("State", "state", cs, onC)}
                          ${sortableTh("CPU", "cpu", cs, onC, { numeric: true })}
                          ${sortableTh("Memory", "memory", cs, onC, { numeric: true })}
                          ${sortableTh("Used / Limit", "usage", cs, onC)}
                          ${sortableTh("Net ↓/↑", "net", cs, onC)}
                          ${sortableTh("Disk R/W", "disk", cs, onC)}
                          ${sortableTh("Flags", "flags", cs, onC)}
                          <th>Watchdog / Cap</th>
                        </tr>
                      </thead>
                      <tbody>
                        ${sortRows(
                          c.containers,
                          cs,
                          HaSocIntegrationSecurityView.CONTAINER_SORT
                        ).map((row) => this._renderContainerRow(row))}
                      </tbody>
                    </table>
                  </div>
                  ${this._renderEditor()}
                  ${this._renderWatchdogActivity()}
                  <p class="muted" style="font-size:11.5px;margin-top:8px;">
                    Updated ${new Date(c.generated_at).toLocaleTimeString()}. CPU/memory are
                    an instantaneous sample — click Refresh to re-poll.
                  </p>
                `}
      </div>
    `;
  }


  private _renderWatchdogBar() {
    const w = this._watchdog;
    if (!w) return nothing;
    const cfg = w.config;
    return html`
      <div
        style="border:1px solid var(--divider-color);border-radius:10px;padding:10px 14px;margin-bottom:12px;"
      >
        <div class="toolbar" style="margin-bottom:${cfg.enabled ? "8px" : "0"};">
          <label style="display:inline-flex;align-items:center;gap:8px;font-weight:600;font-size:13.5px;cursor:pointer;">
            <input
              type="checkbox"
              .checked=${cfg.enabled}
              @change=${(e: Event) => this._setWatchdog({ enabled: (e.target as HTMLInputElement).checked })}
            />
            Resource Watchdog
          </label>
          <span class="muted" style="font-size:12px;">
            ${cfg.enabled
              ? `sampling every ${cfg.interval_seconds}s — acts after ${cfg.sustained_samples} sustained breaches`
              : "off — no automatic detection or action (owner-only setting)"}
          </span>
        </div>
        ${cfg.enabled
          ? html`
              <div class="toolbar" style="gap:14px;margin-bottom:0;">
                <label class="muted" style="font-size:12px;display:inline-flex;align-items:center;gap:6px;">
                  CPU ≥
                  <input type="number" min="10" max="100" style="width:64px;" .value=${String(cfg.default_cpu_percent)}
                    @change=${(e: Event) => this._setWatchdog({ default_cpu_percent: Number((e.target as HTMLInputElement).value) })} />%
                </label>
                <label class="muted" style="font-size:12px;display:inline-flex;align-items:center;gap:6px;">
                  Memory ≥
                  <input type="number" min="10" max="100" style="width:64px;" .value=${String(cfg.default_memory_percent)}
                    @change=${(e: Event) => this._setWatchdog({ default_memory_percent: Number((e.target as HTMLInputElement).value) })} />%
                </label>
                <label class="muted" style="font-size:12px;display:inline-flex;align-items:center;gap:6px;">
                  Default action
                  <select .value=${cfg.default_action}
                    @change=${(e: Event) => this._setWatchdog({ default_action: (e.target as HTMLSelectElement).value as WatchdogAction })}>
                    <option value="alert" ?selected=${cfg.default_action === "alert"}>Alert only</option>
                    <option value="restart" ?selected=${cfg.default_action === "restart"}>Restart add-on</option>
                    <option value="stop" ?selected=${cfg.default_action === "stop"}>Stop add-on</option>
                  </select>
                </label>
                <label class="muted" style="font-size:12px;display:inline-flex;align-items:center;gap:6px;">
                  Sustained samples
                  <input type="number" min="1" max="30" style="width:56px;" .value=${String(cfg.sustained_samples)}
                    @change=${(e: Event) => this._setWatchdog({ sustained_samples: Number((e.target as HTMLInputElement).value) })} />
                </label>
              </div>
              <p class="muted" style="font-size:11.5px;margin:6px 0 0;">
                Home Assistant Core and the Supervisor are always alert-only — the watchdog
                never auto-restarts them, whatever the default. After 3 enforcement actions
                on one container within an hour it downgrades that container to alert-only
                (a restart loop needs a human, not more restarts).
              </p>
            `
          : nothing}
        ${this._wdError
          ? html`<p style="color:var(--error-color,#db4437);font-size:12.5px;margin:6px 0 0;">${this._wdError}</p>`
          : nothing}
      </div>
    `;
  }


  private _wdCell(r: ContainerResource) {
    const w = this._watchdog;
    if (!w) return html`<span class="muted">—</span>`;
    const cfg = w.config;
    const ov = cfg.overrides?.[r.slug] ?? {};
    const cpu = ov.cpu_percent ?? cfg.default_cpu_percent;
    const mem = ov.memory_percent ?? cfg.default_memory_percent;
    const action = r.kind === "addon" ? (ov.action ?? cfg.default_action) : "alert";
    const cap = cfg.hard_limits?.[r.slug];
    const capState = w.hard_limit_state?.[r.slug];
    const capChip = cap
      ? capState
        ? html`<span
            class="pill ${capState.status === "applied" ? "good" : "high"}"
            title=${capState.detail ?? capState.status}
            ><span class="dot"></span>cap ${capState.status}</span
          >`
        : html`<span class="pill medium" title="Configured; waiting for the Probe to apply"
            ><span class="dot"></span>cap pending</span
          >`
      : nothing;
    return html`
      <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
        ${cfg.enabled && ov.enabled !== false
          ? html`<span class="muted" style="font-size:11px;" title="Thresholds → action">
              ${cpu}%/${mem}% → ${action}
            </span>`
          : html`<span class="muted" style="font-size:11px;">off</span>`}
        ${capChip}
        <button
          class="ha-btn"
          style="padding:2px 8px;font-size:11.5px;"
          @click=${() => (this._editSlug = this._editSlug === r.slug ? null : r.slug)}
        >
          ${this._editSlug === r.slug ? "Close" : "Edit"}
        </button>
      </div>
    `;
  }

  private _renderEditor() {
    const slug = this._editSlug;
    const w = this._watchdog;
    const c = this._containers;
    if (!slug || !w || !c) return nothing;
    const row = c.containers.find((x) => x.slug === slug);
    if (!row) return nothing;
    const ov = w.config.overrides?.[slug] ?? {};
    const cap = w.config.hard_limits?.[slug] ?? { memory_mb: null, cpus: null };
    const isAddon = row.kind === "addon";
    return html`
      <div
        style="border:1px solid var(--primary-color);border-radius:10px;padding:12px 14px;margin-top:10px;"
      >
        <div style="font-weight:600;font-size:13.5px;margin-bottom:8px;">
          ${row.name} <span class="muted" style="font-weight:400;">— per-container watchdog & cap</span>
        </div>
        <div class="toolbar" style="gap:14px;">
          <label class="muted" style="font-size:12px;display:inline-flex;align-items:center;gap:6px;">
            CPU ≥
            <input type="number" min="10" max="100" style="width:64px;"
              placeholder=${String(w.config.default_cpu_percent)}
              .value=${ov.cpu_percent != null ? String(ov.cpu_percent) : ""}
              @change=${(e: Event) => {
                const v = (e.target as HTMLInputElement).value;
                this._setWatchdog({ override: { slug, cpu_percent: v ? Number(v) : null } });
              }} />%
          </label>
          <label class="muted" style="font-size:12px;display:inline-flex;align-items:center;gap:6px;">
            Memory ≥
            <input type="number" min="10" max="100" style="width:64px;"
              placeholder=${String(w.config.default_memory_percent)}
              .value=${ov.memory_percent != null ? String(ov.memory_percent) : ""}
              @change=${(e: Event) => {
                const v = (e.target as HTMLInputElement).value;
                this._setWatchdog({ override: { slug, memory_percent: v ? Number(v) : null } });
              }} />%
          </label>
          ${isAddon
            ? html`
                <label class="muted" style="font-size:12px;display:inline-flex;align-items:center;gap:6px;">
                  Action
                  <select .value=${ov.action ?? w.config.default_action}
                    @change=${(e: Event) =>
                      this._setWatchdog({ override: { slug, action: (e.target as HTMLSelectElement).value as WatchdogAction } })}>
                    <option value="alert" ?selected=${(ov.action ?? w.config.default_action) === "alert"}>Alert only</option>
                    <option value="restart" ?selected=${(ov.action ?? w.config.default_action) === "restart"}>Restart</option>
                    <option value="stop" ?selected=${(ov.action ?? w.config.default_action) === "stop"}>Stop</option>
                  </select>
                </label>
              `
            : html`<span class="muted" style="font-size:12px;">action: alert only (never auto-restarted)</span>`}
          <button class="ha-btn" style="font-size:11.5px;" @click=${() => this._setWatchdog({ override: { slug, clear: true } })}>
            Reset to defaults
          </button>
        </div>
        ${isAddon
          ? html`
              <div class="toolbar" style="gap:14px;margin-top:8px;margin-bottom:0;">
                <span style="font-size:12.5px;font-weight:600;">Hard cap (Docker):</span>
                <label class="muted" style="font-size:12px;display:inline-flex;align-items:center;gap:6px;">
                  Memory
                  <input type="number" min="64" step="64" style="width:84px;" placeholder="unlimited"
                    .value=${cap.memory_mb != null ? String(cap.memory_mb) : ""}
                    @change=${(e: Event) => {
                      const v = (e.target as HTMLInputElement).value;
                      this._setWatchdog({ hard_limit: { slug, memory_mb: v ? Number(v) : null, cpus: cap.cpus } });
                    }} /> MB
                </label>
                <label class="muted" style="font-size:12px;display:inline-flex;align-items:center;gap:6px;">
                  CPUs
                  <input type="number" min="0.1" step="0.1" style="width:70px;" placeholder="unlimited"
                    .value=${cap.cpus != null ? String(cap.cpus) : ""}
                    @change=${(e: Event) => {
                      const v = (e.target as HTMLInputElement).value;
                      this._setWatchdog({ hard_limit: { slug, memory_mb: cap.memory_mb, cpus: v ? Number(v) : null } });
                    }} />
                </label>
                <button class="ha-btn" style="font-size:11.5px;"
                  @click=${() => this._setWatchdog({ hard_limit: { slug, memory_mb: null, cpus: null } })}>
                  Remove cap
                </button>
              </div>
              <p class="muted" style="font-size:11.5px;margin:6px 0 0;">
                ⚠ Hard caps are real Docker limits applied by the HA SOC Probe add-on. They
                require the Probe's <strong>Protection Mode to be disabled</strong> — a
                root-equivalent grant to that add-on (its security rating drops
                accordingly) — and are re-applied automatically every ~60s so they survive
                Supervisor recreating the container on updates. A memory cap means the
                kernel OOM-kills the add-on's process when it exceeds the cap — Supervisor's
                own add-on watchdog then restarts it if enabled.
              </p>
            `
          : nothing}
      </div>
    `;
  }

  private _renderWatchdogActivity() {
    const w = this._watchdog;
    if (!w) return nothing;
    const outcomes = Object.entries(w.containers)
      .filter(([, s]) => s.last_outcome)
      .map(([slug, s]) => ({ slug, text: s.last_outcome as string }));
    if (!outcomes.length) return nothing;
    return html`
      <div style="margin-top:10px;">
        <div style="font-size:12px;font-weight:600;color:var(--secondary-text-color);margin-bottom:4px;">
          RECENT WATCHDOG ACTIVITY
        </div>
        ${outcomes.map(
          (o) => html`
            <div class="muted" style="font-size:12px;font-family:var(--ha-font-family-code, monospace);">
              ${o.slug}: ${o.text}
            </div>
          `
        )}
      </div>
    `;
  }

  private _classificationBadge(classification: string | null) {
    if (!classification) return html`<span class="muted">—</span>`;
    const tone =
      classification === "clean_reboot"
        ? "good"
        : classification === "kernel_fault"
          ? "high"
          : "medium";
    const label =
      classification === "clean_reboot"
        ? "clean reboot"
        : classification === "kernel_fault"
          ? "kernel fault"
          : classification === "core_restart"
            ? "core restart"
            : "silent stop";
    return html`<span class="pill ${tone}"><span class="dot"></span>${label}</span>`;
  }

  private _renderCrashForensics() {
    const crash = this._crash;
    return html`
      <div class="card">
        <div class="toolbar">
          <h3 style="margin:0;flex:1;">Crash Forensics</h3>
          <button class="ha-btn" ?disabled=${this._crashLoading} @click=${() => this._loadCrash()}>
            ${this._crashLoading ? "Refreshing…" : "Refresh"}
          </button>
        </div>
        <p class="muted" style="margin-top:-4px;font-size:12.5px;">
          A heartbeat file plus a clean-stop marker notice when the previous run stopped
          uncleanly — a silent host hang or kernel fault, not a logged Core crash — and
          auto-collect the previous boot's journal tail, Supervisor/host status, and
          container state into a bundle before the next boot's log churn rotates the
          evidence away. See docs/CRASH-FORENSICS.md.
        </p>

        ${this._crashLoading && !crash
          ? html`<div class="empty">Loading crash forensics…</div>`
          : !crash
            ? html`<div class="empty">
                ${this._crashError ?? "Crash forensics status isn't available right now."}
              </div>`
            : html`
                <div
                  style="border:1px solid var(--divider-color);border-radius:10px;padding:10px 14px;margin-bottom:12px;"
                >
                  <div class="toolbar" style="margin-bottom:0;">
                    <span style="font-weight:600;font-size:13.5px;">
                      Heartbeat ${crash.enabled ? "enabled" : "disabled"}
                    </span>
                    <span class="muted" style="font-size:12px;">
                      ${crash.enabled
                        ? `every ${crash.heartbeat_interval_seconds}s`
                        : "no automatic unclean-stop detection (owner-only setting)"}
                    </span>
                    <span class="spacer"></span>
                    ${crash.last_check?.heartbeat?.ts
                      ? html`<span class="muted" style="font-size:12px;">
                          last heartbeat ${new Date(crash.last_check.heartbeat.ts).toLocaleString()}
                        </span>`
                      : html`<span class="muted" style="font-size:12px;">no heartbeat recorded yet</span>`}
                  </div>
                </div>

                <div class="toolbar" style="gap:10px;margin-bottom:10px;">
                  <button
                    class="ha-btn"
                    ?disabled=${!this._isOwner || this._crashCollecting}
                    @click=${() => this._crashCollectNow()}
                  >
                    ${this._crashCollecting ? "Collecting…" : "Collect now (dry run)"}
                  </button>
                  ${!this._isOwner
                    ? html`<span class="muted" style="font-size:12px;">Owner only.</span>`
                    : nothing}
                  ${this._crashCollectResult
                    ? html`<span class="muted" style="font-size:12px;">
                        Bundle <code>${this._crashCollectResult.id}</code> collected
                        (${this._classificationBadge(this._crashCollectResult.classification)}).
                      </span>`
                    : nothing}
                </div>

                ${this._crashError
                  ? html`<p style="color:var(--error-color,#db4437);font-size:12.5px;">${this._crashError}</p>`
                  : nothing}
                ${this._crashFileError
                  ? html`<p style="color:var(--error-color,#db4437);font-size:12.5px;">${this._crashFileError}</p>`
                  : nothing}
                ${this._crashFeedback
                  ? html`<p class="muted" style="font-size:12px;">${this._crashFeedback}</p>`
                  : nothing}

                ${!crash.bundles.length
                  ? html`<div class="empty">
                      No unclean stops recorded since crash forensics was enabled.
                    </div>`
                  : html`
                      <div style="overflow-x:auto;">
                        <table>
                          <thead>
                            <tr>
                              <th></th>
                              <th>Timestamp</th>
                              <th>Classification</th>
                              <th>Gap</th>
                              <th>Top suspects</th>
                              <th>Size</th>
                            </tr>
                          </thead>
                          <tbody>
                            ${crash.bundles.map((b) => this._renderCrashBundleRow(b))}
                          </tbody>
                        </table>
                      </div>
                    `}
              `}
      </div>
    `;
  }

  private _renderCrashBundleRow(b: CrashBundle) {
    const expanded = this._crashExpanded === b.id;
    const top3 = b.suspects.slice(0, 3);
    return html`
      <tr>
        <td>
          <button class="ha-btn" style="padding:2px 8px;font-size:11.5px;" @click=${() => this._toggleCrashRow(b.id)}>
            ${expanded ? "Close" : "Expand"}
          </button>
        </td>
        <td class="muted" style="font-size:12px;">${b.ts ? new Date(b.ts).toLocaleString() : "—"}</td>
        <td>${this._classificationBadge(b.classification)}</td>
        <td class="num">${b.gap_seconds != null ? `${Math.round(b.gap_seconds)}s` : "—"}</td>
        <td style="font-size:12px;">
          ${top3.length
            ? top3.map((s) => html`<div>${s.kind}: ${s.subject}</div>`)
            : html`<span class="muted">none identified</span>`}
        </td>
        <td class="muted" style="font-size:12px;">${this._fmtBytes(b.size_bytes)}</td>
      </tr>
      ${expanded
        ? html`
            <tr>
              <td colspan="6">${this._renderCrashBundleFiles(b)}</td>
            </tr>
          `
        : nothing}
    `;
  }

  private _renderCrashBundleFiles(b: CrashBundle) {
    return html`
      <div style="padding:8px 4px;">
        ${CRASH_BUNDLE_FILES.map((file) => {
          const key = `${b.id}/${file}`;
          const content = this._crashFiles[key];
          return html`
            <div style="border:1px solid var(--divider-color);border-radius:8px;padding:8px 10px;margin-bottom:8px;">
              <div class="toolbar" style="margin-bottom:0;gap:8px;">
                <span style="font-family:var(--ha-font-family-code, monospace);font-size:12px;flex:1;">
                  ${file}
                </span>
                <button class="ha-btn" style="font-size:11.5px;" @click=${() => this._viewCrashFile(b.id, file)}>
                  View
                </button>
                <button
                  class="ha-btn"
                  style="font-size:11.5px;"
                  @click=${() => this._exportCrashFile(b.id, file, "copy")}
                >
                  Copy
                </button>
                <button
                  class="ha-btn"
                  style="font-size:11.5px;"
                  @click=${() => this._exportCrashFile(b.id, file, "download")}
                >
                  Download
                </button>
              </div>
              ${content !== undefined
                ? html`
                    <pre
                      style="max-height:280px;overflow:auto;font-size:11.5px;font-family:var(--ha-font-family-code, monospace);white-space:pre-wrap;word-break:break-word;margin:8px 0 0;"
                    >
${content.slice(0, 50_000)}${content.length > 50_000 ? "\n… (truncated in this view)" : ""}</pre
                    >
                  `
                : nothing}
            </div>
          `;
        })}
      </div>
    `;
  }

  private _renderContainerRow(r: ContainerResource) {
    const highMem = r.flags.includes("high_memory");
    const highCpu = r.flags.includes("high_cpu");
    const kindLabel = r.kind === "addon" ? "Add-on" : r.kind === "core" ? "Core" : "Supervisor";
    return html`
      <tr>
        <td>
          <div style="font-weight:600;">${r.name}</div>
          <div class="muted" style="font-size:11.5px;">${kindLabel}${r.slug ? ` · ${r.slug}` : ""}</div>
        </td>
        <td>
          ${r.state === "started" || r.kind !== "addon"
            ? html`<span class="muted">running</span>`
            : html`<span class="pill high"><span class="dot"></span>${r.state ?? "stopped"}</span>`}
        </td>
        <td class="num">${this._pctCell(r.cpu_percent, highCpu)}</td>
        <td class="num">${this._pctCell(r.memory_percent, highMem)}</td>
        <td class="muted" style="font-size:12px;">
          ${this._fmtBytes(r.memory_usage)} / ${this._fmtBytes(r.memory_limit)}
        </td>
        <td class="muted" style="font-size:12px;">
          ${this._fmtBytes(r.network_rx)} / ${this._fmtBytes(r.network_tx)}
        </td>
        <td class="muted" style="font-size:12px;">
          ${this._fmtBytes(r.blk_read)} / ${this._fmtBytes(r.blk_write)}
        </td>
        <td>
          ${r.flags.length
            ? html`<div class="chips">
                ${r.flags.map(
                  (f) => html`<span class="pill high"><span class="dot"></span>${
                    f === "high_memory" ? "high memory" : f === "high_cpu" ? "high CPU" : f.replace("_", " ")
                  }</span>`
                )}
              </div>`
            : html`<span class="muted">—</span>`}
        </td>
        <td>${this._wdCell(r)}</td>
      </tr>
    `;
  }

  private _renderRow(r: IntegrationSecurityRow) {
    const g = r.github;
    return html`
      <tr>
        <td>
          <div style="font-weight:600;">${r.name}</div>
          <div class="muted" style="font-size:11.5px;">
            ${r.domain}${r.version ? html` · v${r.version}` : ""}
          </div>
          ${r.flags.length
            ? html`<div class="chips" style="margin-top:3px;">
                ${r.flags.map(
                  (f) => html`<span class="pill high"><span class="dot"></span>${FLAG_LABEL[f] ?? f}</span>`
                )}
              </div>`
            : nothing}
        </td>
        <td>
          <span class="pill ${TIER_TONE[r.tier]}"><span class="dot"></span>${TIER_LABEL[r.tier]}</span>
        </td>
        <td class="muted">${r.quality_scale ?? "—"}</td>
        <td>
          ${r.license_present === null
            ? html`<span class="muted">—</span>`
            : r.license_present
              ? html`<span class="muted" title="License file present">yes</span>`
              : html`<span class="pill medium" title="No license file found"><span class="dot"></span>none</span>`}
        </td>
        <td>
          ${r.scanner_findings > 0
            ? html`<span class="pill high"><span class="dot"></span>${r.scanner_findings}</span>`
            : html`<span class="muted">0</span>`}
        </td>
        <td>
          ${!g
            ? this._notCollected()
            : g.commit_verified === null
              ? html`<span class="muted">?</span>`
              : g.commit_verified
                ? html`<span class="pill good" title="Default-branch head commit is signed/verified"
                    ><span class="dot"></span>signed</span
                  >`
                : html`<span class="muted" title="No verified signature on the head commit">unsigned</span>`}
        </td>
        <td>
          ${!g
            ? this._notCollected()
            : g.archived
              ? html`<span class="pill high" title="Repository is archived"><span class="dot"></span>archived</span>`
              : g.has_release === null
                ? html`<span class="muted">?</span>`
                : g.has_release
                  ? html`<span class="muted" title=${g.latest_release_tag ?? ""}>tagged</span>`
                  : html`<span class="pill medium" title="No published release — installs branch HEAD"
                      ><span class="dot"></span>branch</span
                    >`}
        </td>
        <td class="muted">${!g ? this._notCollected() : (g.stars ?? "—")}</td>
        <td class="muted" style="font-size:11.5px;">
          ${!g ? this._notCollected() : g.pushed_at ? new Date(g.pushed_at).toLocaleDateString() : "—"}
        </td>
      </tr>
    `;
  }
}
