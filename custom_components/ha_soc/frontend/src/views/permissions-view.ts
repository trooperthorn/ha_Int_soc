import { html, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import { sharedStyles } from "../styles";
import { HaSocCustomizableView } from "../customizable-view";
import type { LayoutSection } from "../customize";
import { SortState, sortRows, sortableTh } from "../sortable";
import {
  HaSocUser,
  PermissionsDashboard,
  fetchUsers,
  fetchDashboards,
  fetchDashboardConfig,
  setViewVisibility,
  setDashboardFlags,
  checkDrift,
} from "../data/ha-soc-ws";

// How a view's `visible` reads: absent or true is everyone, false is nobody,
// a list of {user} entries is those users only.
type Visibility = "everyone" | "nobody" | "users";

interface ViewRow {
  // null when the view has no `path`; such a view cannot be addressed
  // reliably (a position shifts on reorder), so it is shown read-only.
  path: string | null;
  title: string;
  visibility: Visibility;
  visibleUserIds: string[];
}

const READ_ONLY_TEXT: Record<string, string> = {
  yaml:
    "This dashboard is in YAML mode. Home Assistant refuses every save on a YAML dashboard, so " +
    "view visibility, require_admin and show in sidebar are set in its YAML (the view's `visible:` " +
    "and the `dashboards:` entry in configuration.yaml).",
  built_in:
    "This is the legacy built-in default dashboard. It has no dashboard entry, so require_admin " +
    "and show in sidebar cannot be set on it; view visibility still can.",
};

function parseVisibility(visible: unknown): Pick<ViewRow, "visibility" | "visibleUserIds"> {
  if (visible === false) return { visibility: "nobody", visibleUserIds: [] };
  if (Array.isArray(visible)) {
    const ids = visible
      .map((x: any) => (x && typeof x === "object" ? x.user : null))
      .filter((id: unknown): id is string => typeof id === "string");
    return { visibility: "users", visibleUserIds: ids };
  }
  return { visibility: "everyone", visibleUserIds: [] };
}

@customElement("ha-soc-permissions-view")
export class HaSocPermissionsView extends HaSocCustomizableView {
  protected get viewId() {
    return "permissions";
  }

  static styles = sharedStyles;

  @state() private _users: HaSocUser[] = [];
  @state() private _dashboards: PermissionsDashboard[] = [];
  @state() private _selected: string | null | undefined = undefined;
  @state() private _views: ViewRow[] = [];
  @state() private _loading = true;
  // Non-null when the users/dashboards load failed; rendered distinctly, never an empty matrix.
  @state() private _error: string | null = null;
  @state() private _drift: Record<string, unknown>[] = [];
  @state() private _viewsError: string | null = null;
  // The server's reason for the most recent rejected action; rendered inline above the matrix.
  @state() private _writeError: string | null = null;
  @state() private _sort: SortState | null = null;

  connectedCallback(): void {
    super.connectedCallback();
    this._load();
  }

  private async _load() {
    this._loading = true;
    this._error = null;
    try {
      const [users, dashboards] = await Promise.all([
        fetchUsers(this.hass),
        fetchDashboards(this.hass),
      ]);
      this._users = users.filter((u) => u.is_active);
      this._dashboards = dashboards;
      if (this._selected === undefined && dashboards.length) {
        this._selected = dashboards[0].url_path ?? null;
      }
      if (this._selected !== undefined) await this._loadViews();
    } catch (e: any) {
      this._error = e?.message ?? String(e);
    } finally {
      this._loading = false;
    }
  }

  private async _loadViews() {
    // fetchDashboardConfig rejects with `not_found` for a dashboard with no saved config (e.g. the auto-generated default).
    this._viewsError = null;
    try {
      const config = await fetchDashboardConfig(this.hass, this._selected ?? null);
      const views = (config?.views as any[]) ?? [];
      this._views = views.map((v, i) => ({
        path: typeof v?.path === "string" && v.path ? v.path : null,
        title: v?.title ?? v?.path ?? `View ${i + 1}`,
        ...parseVisibility(v?.visible),
      }));
    } catch (e: any) {
      this._views = [];
      this._viewsError =
        e?.code === "not_found"
          ? "This dashboard has no saved layout yet: Home Assistant is showing an auto-generated default until someone opens and customizes it in the dashboard editor. There's nothing here for the permissions matrix to manage until then."
          : `Could not load this dashboard's views: ${e?.message ?? e}`;
    }
  }

  private async _onSelectDashboard(e: Event) {
    const value = (e.target as HTMLSelectElement).value;
    this._selected = value === "__default__" ? null : value;
    await this._loadViews();
  }

  private _userVisible(view: ViewRow, userId: string): boolean {
    if (view.visibility === "everyone") return true;
    if (view.visibility === "nobody") return false;
    return view.visibleUserIds.includes(userId);
  }

  // Unchecking a user writes the remaining users explicitly. Unchecking the
  // last one writes visible: false (hidden from everyone); it no longer
  // resets the view to visible-for-all. Only "Everyone" writes visible: true.
  private async _onToggleUser(e: Event, view: ViewRow, userId: string) {
    const box = e.target as HTMLInputElement;
    const wasVisible = this._userVisible(view, userId);
    // Judged against active users only: inactive accounts are not columns,
    // and their stale ids are dropped from the list on the next write.
    const current = this._users.map((u) => u.id).filter((id) => this._userVisible(view, id));
    const next = wasVisible ? current.filter((id) => id !== userId) : [...current, userId];
    await this._writeVisibility(view, next, false, () => {
      box.checked = wasVisible;
    });
  }

  // Everyone writes visible: true, which also covers users added later.
  // Unchecking it lists every active user explicitly: nobody loses the view
  // now, and accounts created later do not get it.
  private async _onToggleEveryone(e: Event, view: ViewRow) {
    const box = e.target as HTMLInputElement;
    const wasEveryone = view.visibility === "everyone";
    if (wasEveryone) {
      await this._writeVisibility(view, this._users.map((u) => u.id), false, () => {
        box.checked = true;
      });
    } else {
      await this._writeVisibility(view, [], true, () => {
        box.checked = false;
      });
    }
  }

  private async _writeVisibility(
    view: ViewRow,
    userIds: string[],
    everyone: boolean,
    rollback: () => void
  ) {
    if (view.path === null) return;
    this._writeError = null;
    try {
      await setViewVisibility(this.hass, this._selected ?? null, view.path, userIds, everyone);
      await this._loadViews();
    } catch (err: any) {
      // Reset the DOM checkbox directly: the bound value never changed, so a re-render would leave the toggle standing.
      rollback();
      this._writeError = `The visibility change for "${view.title}" was rejected: ${
        err?.message ?? err?.code ?? "unknown error"
      }. The checkbox was restored to the saved state.`;
    }
  }

  private async _onToggleFlag(
    e: Event,
    dashboardId: string,
    flag: "require_admin" | "show_in_sidebar",
    value: boolean
  ) {
    const box = e.target as HTMLInputElement;
    this._writeError = null;
    try {
      // Core's own lovelace/dashboards/update (admin): the same write as
      // Settings > Dashboards, audited from the panel registry diff.
      await setDashboardFlags(this.hass, dashboardId, { [flag]: value });
      await this._load();
    } catch (err: any) {
      // Same rollback as _onToggleUser: reset the DOM checkbox itself.
      box.checked = !value;
      this._writeError = `The ${flag} change was rejected: ${
        err?.message ?? err?.code ?? "unknown error"
      }. The checkbox was restored to the saved state.`;
    }
  }

  private async _onCheckDrift() {
    this._writeError = null;
    try {
      this._drift = await checkDrift(this.hass);
    } catch (err: any) {
      // A failed drift check must not look like "no drift"; say it failed.
      this._writeError = `Drift check failed: ${err?.message ?? err}`;
    }
  }

  render() {
    if (this._loading) return html`<div class="empty">Loading dashboards…</div>`;
    if (this._error)
      return html`
        <div class="card" style="border:1px solid var(--error-color,#db4437);">
          <h3>Could not load the Permissions Matrix</h3>
          <p style="font-size:13px;">${this._error}</p>
          <button class="ha-btn" @click=${() => this._load()}>Retry</button>
        </div>
      `;

    const current = this._dashboards.find((d) => (d.url_path ?? null) === (this._selected ?? null));
    const flagsEditable = Boolean(current?.editable_flags && current.id);
    const viewsEditable = Boolean(current?.editable_views);
    const readOnlyText = current?.read_only_reason ? READ_ONLY_TEXT[current.read_only_reason] : null;

    const sections: LayoutSection[] = [
      {
        id: "permissions",
        title: "Permissions Matrix",
        hideable: false,
        render: () => html`
      <div class="card">
        <h3>Permissions Matrix</h3>
        <p class="muted" style="margin-top:-8px;font-size:12.5px;">
          <span class="tag cosmetic">UI-only</span> View/card visibility and
          <code>require_admin</code> change what a user's own frontend renders. Any
          authenticated user can still fetch a dashboard's full config over the
          websocket API. The only real access-control lever is a user's
          admin/non-admin group, managed in the Users &amp; Access tab.
          See docs/security.md, "What can and cannot be changed, and why".
        </p>
        <div class="toolbar">
          <select .value=${this._selected ?? "__default__"} @change=${this._onSelectDashboard}>
            ${this._dashboards.map(
              (d) =>
                html`<option value=${d.url_path ?? "__default__"}>
                  ${d.title ?? d.url_path ?? "Overview (built-in default)"}${d.mode === "yaml" ? " (YAML)" : ""}
                </option>`
            )}
          </select>
          ${current
            ? html`
                <label style="font-size:12.5px;display:flex;align-items:center;gap:4px;">
                  <input
                    type="checkbox"
                    .checked=${!!current.require_admin}
                    ?disabled=${!flagsEditable}
                    title=${flagsEditable ? "" : readOnlyText ?? ""}
                    @change=${(e: Event) =>
                      this._onToggleFlag(
                        e,
                        current.id as string,
                        "require_admin",
                        (e.target as HTMLInputElement).checked
                      )}
                  />
                  require_admin
                </label>
                <label style="font-size:12.5px;display:flex;align-items:center;gap:4px;">
                  <input
                    type="checkbox"
                    .checked=${current.show_in_sidebar !== false}
                    ?disabled=${!flagsEditable}
                    title=${flagsEditable ? "" : readOnlyText ?? ""}
                    @change=${(e: Event) =>
                      this._onToggleFlag(
                        e,
                        current.id as string,
                        "show_in_sidebar",
                        (e.target as HTMLInputElement).checked
                      )}
                  />
                  show in sidebar
                </label>
              `
            : nothing}
          <span class="spacer"></span>
          <button class="ha-btn" @click=${this._onCheckDrift}>Check drift</button>
        </div>

        ${readOnlyText
          ? html`<p class="muted" style="font-size:12.5px;">${readOnlyText}</p>`
          : nothing}
        ${this._writeError
          ? html`<p style="font-size:12.5px;color:var(--error-color,#db4437);">
              ${this._writeError}
            </p>`
          : nothing}
        ${this._drift.length
          ? html`<p style="font-size:12.5px;color:var(--warning-color);">
              ${this._drift.length} view(s) no longer match the policy last applied here, likely edited directly in the dashboard editor.
            </p>`
          : nothing}

        ${!this._views.length
          ? html`<div class="empty">
              ${this._viewsError ?? "This dashboard has no views."}
            </div>`
          : (() => {
              // Accessors are built inline because the user columns are
              // dynamic. With no sort chosen the dashboard's own view order
              // stands (it is the order users see in the dashboard itself);
              // a user column sorts by that user's visibility flag so
              // "what can user X see" groups together.
              const accessors: Record<string, (v: ViewRow) => unknown> = {
                view: (v) => v.title,
                everyone: (v) => v.visibility === "everyone",
              };
              for (const u of this._users) {
                accessors[`user:${u.id}`] = (v) => this._userVisible(v, u.id);
              }
              const rows = sortRows(this._views, this._sort, accessors);
              const s = this._sort;
              const on = (n: SortState) => (this._sort = n);
              return html`
              <table>
                <thead>
                  <tr>
                    ${sortableTh("View", "view", s, on)}
                    ${sortableTh("Everyone", "everyone", s, on)}
                    ${this._users.map((u) => sortableTh(u.name ?? u.id, `user:${u.id}`, s, on))}
                  </tr>
                </thead>
                <tbody>
                  ${rows.map(
                    (v) => html`
                      <tr>
                        <td>
                          ${v.title}
                          ${v.visibility === "nobody"
                            ? html`<span class="pill info" style="margin-left:6px;"><span class="dot"></span>hidden from everyone</span>`
                            : nothing}
                          ${v.path === null
                            ? html`<div class="muted" style="font-size:11px;">
                                No URL path set on this view, so it cannot be changed here. Give it a
                                path in the view settings.
                              </div>`
                            : nothing}
                        </td>
                        <td>
                          <input
                            type="checkbox"
                            .checked=${v.visibility === "everyone"}
                            ?disabled=${!viewsEditable || v.path === null}
                            title="Visible to every user, including accounts created later"
                            @change=${(e: Event) => this._onToggleEveryone(e, v)}
                          />
                        </td>
                        ${this._users.map((u) => {
                          const visible = this._userVisible(v, u.id);
                          return html`
                            <td>
                              <input
                                type="checkbox"
                                .checked=${visible}
                                ?disabled=${!viewsEditable || v.path === null}
                                @change=${(e: Event) => this._onToggleUser(e, v, u.id)}
                              />
                            </td>
                          `;
                        })}
                      </tr>
                    `
                  )}
                </tbody>
              </table>
            `;
            })()}
      </div>
        `,
      },
    ];
    return this._renderSections(sections);
  }
}
