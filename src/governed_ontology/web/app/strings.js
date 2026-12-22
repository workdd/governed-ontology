// Every text the app shows, in one place: a translation replaces the values of this object.
// {name} stands for a value the caller gives.
const TEXT = {
  app: {
    skip: "Skip to the content", view_as: "View as", login_option: "{login} (your login)", search: "Find by name or key",
    search_none: "Nothing found that this role may see", sample: "Sample data, read only", copy: "Static copy, read only", graph: "Graph {graph}",
    signed_in: "Signed in as {login}", readonly: "Read only. The database decides every row.",
    everything: "This login bypasses row-level security, so it sees every current row. Pick a role in View as to see what that role sees.",
    no_spec: "No version of this graph is applied yet. Run governed-ontology quickstart, or init and apply, and reload this page.",
    loading: "Loading", failed: "This could not be read", not_in_copy: "This is not part of the static copy", utc: "UTC", now: "now",
    none: "none", retry: "Try again", as_login: "Read as your login {login}, not as the role in View as.",
    clipboard: "Copy", copied: "Copied",
  },
  nav: {
    explore: "Explore", compare: "Compare roles", changes: "Changes", access: "Access", versions: "Versions", loads: "Loads", query: "Query",
    label: "Screens",
  },
  tour: {  // for the public demo's data, demos/market
    label: "Tour", open: "Take the tour", step: "{n} of {all}", next: "Next", back: "Back", close: "Close the tour", done: "Explore on your own",
    title_1: "One graph, and who is looking at it", text_1: "This is a made-up market as sales_all sees it, a role that works in both regions. Every dot is a row of the database: a customer, an order, a product.",
    title_2: "Another role, the same graph", text_2: "Now it is sales_north. Customers of the south are gone, and so are their orders. The database leaves them out, so an AI agent that asks as this role cannot get them either.",
    title_3: "Any date in the past", text_3: "What sales_south saw on May 1, compared with March 1. Nora moved to the south in April, so Nora counts as added for this team. Drag the handles on the timeline to compare other dates.",
    title_4: "Why a node is visible", text_4: "Nora, today. The panel names the grant and the row rule that let sales_south read this customer, and what has changed since. Click any other node to ask the same.",
  },
  explore: {
    title_now: "What {role} sees now", title_at: "What {role} saw on {at}", title_known: ", as known {known}",
    data: "Data", model: "Model", fit: "Fit", tidy: "Tidy up", zoom_in: "Zoom in", zoom_out: "Zoom out", mode: "Show",
    counts: "{v} nodes, {e} links", sampled: "A sample: {labels} have more. Search, or open a node's links, to reach the rest.",
    empty: "{role} sees nothing here at this time.", empty_grant: "It has no grant on any label of this graph. Pick another role in View as.", empty_help: "Pick another role in View as, or a later stop on the timeline.",
    denied: "{label}: no grant", hide: "Hide or show {label}", graph_label: "Graph of what {role} sees. The panel beside it lists the same labels and counts.",
    since: "Since {from}", added: "added", removed: "removed", changed: "changed", more_changes: "More changes than are marked here.",
    not_compared: "Not compared, because the role could not read them at one of the two: {labels}", no_change: "No change that this role may see",
    summary: "What this role sees", links: "Links", labels: "Labels", rules: "Reader of {n} of {all} labels", last_load: "Last load", applied: "Applied version",
    hint: "Click a node to see why this role may read it.", locked: "No grant",
    model_hint: "Click a label to see who may read it.",
  },
  node: {
    close: "Close", key: "{label}, key {key}", why: "Why this role sees it", properties: "Properties", history: "History of this node",
    connected: "Linked to", expand: "Show its links", grant: "Grant: {via} reads {label}.", grant_member: "Grant: {role} is in {via}, which reads {label}.",
    rule: "Row rule: {column} = {value}, and {role} is in {needed}.", rule_open: "Row rule: {column} is empty, and such rows are open to every reader.",
    rule_edge: "Row rule: the row follows its {edge} parent, and {role} is in {needed}.",
    rule_edge_open: "Row rule: the row follows its {edge} parent.", rule_none: "No row rule: a reader of the label sees every row.",
    past: "It is a past instant, so the access of that time applies as well as the access of today.",
    bypass: "{role} bypasses row-level security, so no rule limits it.", added: "added", removed: "removed", changed: "changed",
    history_partial: "Older loads are not looked at.", history_none: "No change since the oldest load looked at.",
    history_absent: "This store does not list a node's history here.", gone: "{role} does not see this node at this time.",
    entered: "A node counts as added when it comes into this role's reach.",
  },
  label: {
    vertex: "Node label", edge: "Link from {from} to {to}", readers: "Who may read it", rows: "Which rows", rows_all: "Every row, for each reader",
    rows_column: "Rows whose {column} matches the role {role}", rows_edge: "The rows whose {edge} parent the reader may see",
    visible: "Visible to {role}", none: "{role} has no grant on it", table: "Source table", about: "About", properties: "Properties", inferred: "inferred",
  },
  time: {
    title: "Timeline", prev: "Earlier", next: "Later", play: "Play", pause: "Pause", compare: "Compare", compare_off: "Stop comparing",
    showing: "Showing {at}", from: "From {at}", latest: "now", known: "Known at", known_now: "now", known_before: "before the {at} load",
    known_help: "What the graph held at that moment, before later loads corrected it", slider: "Instant shown", slider_from: "Compare from",
    one: "One load so far. After the next one you can move between them here.", none: "No load yet, so there is no past to move through.",
    no_past: "This store keeps the current graph only, so there are no past instants.", bar: "{at}: {added} added, {removed} removed, {changed} changed",
    bars: "Bars: nodes added, removed and changed by each load", older: "Older instants are left out. governed-ontology timeline lists them.",
    fixed: "Fixed in a static copy", thinned: "thinned by prune",
  },
  compare: {
    title: "Compare roles", lead: "One query, run side by side under different roles and times. The database applies the grants, the row rules and the time; each column shows the settings it ran with.",
    columns: "Columns", run: "Run side by side", edit: "Query", rows: "Rows", settings: "SQL settings", none: "Nothing to compare yet: no version is applied.",
    role: "role {role}", login: "your login", as_of: "as of {at}", as_of_now: "as of now", known: "known at {at}",
    denied: "No grant on {label}", returned: "Rows returned: {n}", cut: ", cut off", sample: "; drawing a sample of {labels}",
    visible: "visible", hidden: "not visible to this column, another column sees it", locked: "label not granted",
    in_sample: "not in this column's sample: it may be visible", unseen: "not visible in this column", pick: "Comparison",
  },
  changes: {
    title: "Changes", lead: "Nodes and links added, removed and changed between two instants, as {role} sees them. A row that came into its reach counts as added.",
    pick: "Pick two instants on the timeline: the outlined handle is the start, the filled one the end.", from_to: "{from} to {to}", change: "Change", label: "Label", key: "Key",
    what: "What", was: "was {from} to {to}", none: "No change that this role may see", more: "More changes are left out. governed-ontology changes lists them.",
    rows: "Rows visible at each load", no_access: "no access", all: "All", need_two: "There is only one instant so far, so there is nothing to compare.",
    not_compared: "Not compared, because this role could not read them at one of the two: {labels}",
  },
  access: {
    title: "Access", lead: "Rows each role sees, per label. Pick a role to look through its eyes.", role: "Role", roles: "Roles",
    roles_hint: "readers of the applied spec", reload: "Show", audit: "Check against the rules", audit_head: "Check", at: "as of {at}",
    ok: "matches", leak: "sees rows it should not", over: "misses rows it should see", no_grant: "no grant", no_switch: "your login cannot switch to this role",
    rules: "Rules", label: "Label", kind: "Kind", table: "Source table", readers: "Readers", rows: "Row rule", running: "checking", every: "every row",
    open: "View as {role}", key_count: "rows visible",
  },
  versions: {
    title: "Versions", lead: "Versions of the ontology and who approved them. Pick two to see what changed.", version: "Version", status: "Status",
    proposed: "Proposed by", approvers: "Approved by", certified: "Certified", applied: "Applied", from: "From", to: "To", show: "Show changes",
    change: "Change", label: "Label", detail: "Detail", flags: "Note", none: "No changes", widens: "widens access", inferred: "inferred", empty: "No version yet",
    current: "in use",
  },
  loads: {
    title: "Loads", lead: "Each graph's schedule, how fresh its data is, and its latest load runs, failed ones too. The login that loads and the graph's approvers see them. Nothing here starts a load.",
    zone: "Times are {zone}.", none: "No load runs that this role may see", none_help: "Runs are shown to the login that loads and to the graph's approvers.",
    sample: "These graphs, times and errors are made up, to show what the login that loads sees. The roles in this demo only read, and readers see no load runs.",
    graph: "Graph", data: "Data", success: "Last success", ago: "{age} ago", none_seen: "none seen", schedule: "Schedule", not_recorded: "not recorded",
    next: "Next run", last: "Last run", max_age: "Max age", not_set: "not set", missed: "missed a run", none_since: "none since {at}", since: "since {at}",
    took_title: "How long {graph} takes to load", no_finished: "No finished run yet", chart: "How long each load run took",
    run: "{at}: {status}, {took}, started by {trigger}", good: "succeeded", bad: "failed or interrupted", failures: "Failures", no_failures: "No failed run recorded",
    started: "Started", result: "Result", by: "Started by", error: "Error", latest: "Latest runs", finished: "Finished", took: "Took", version: "Version",
    read: "Source rows read", created: "Versions created", closed: "Versions closed", before: "Loaded before runs were recorded",
  },
  query: {
    title: "Query", lead_cypher: "Read-only Cypher, run as {role} at the instant on the timeline. Name the RETURN items in Columns, separated by commas.",
    lead_sql: "Read-only SQL, run as {role} at the instant on the timeline. This graph is stored in plain PostgreSQL tables, one per label, which has no Cypher.",
    columns: "Columns", run: "Run", none: "No rows visible", done: "Rows: {n}{cut}, as of {at}", cut: ", cut off", text: "Query",
    copy: "This is a static copy, so queries do not run here. On your own database:",
  },
};

export function t(path, values = {}) {
  const [area, name] = path.split(".");
  const text = TEXT[area]?.[name];
  if (text === undefined) throw new Error(`no text ${path}`);
  return text.replace(/\{(\w+)\}/g, (m, k) => (k in values ? String(values[k]) : m));
}
