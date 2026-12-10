/* A static viewer: indexed files are scanned sequentially; observations stay unchanged. */
export function csvCell(value) {
  if (value === null || value === undefined) return "";
  const text = String(value);
  return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
}

function geographyMap(dataset) {
  return new Map((dataset.place_options || []).map(place => [place.value, place.geography]));
}

export function selectData(dataset, rows, filters = {}) {
  const indexes = new Map(dataset.columns.map((column, index) => [column, index]));
  const records = dataset.kind === "records", availableFields = dataset.fields || dataset.columns.map(name => ({ name }));
  const requested = records ? new Set(filters.fieldNames ?? availableFields.map(field => field.name)) : new Set(filters.variableIds ?? dataset.variables.map(v => v.variable_id));
  const variables = records ? [] : dataset.variables.filter(v => requested.has(v.variable_id) && (!filters.geography || !v.geographies?.length || v.geographies.includes(filters.geography)));
  const fields = records ? availableFields.filter(field => requested.has(field.name)) : [];
  if (!(records ? fields.length : variables.length)) throw new Error(records ? "Select at least one source field." : "Select at least one variable compatible with these filters.");
  if (filters.start && filters.end && filters.start > filters.end) throw new Error("The start date must be on or before the end date.");
  const selectedIds = new Set(variables.map(v => v.variable_id));
  const selectedColumns = new Set([...dataset.context_columns, ...(records ? fields.map(field => field.name) : variables.map(v => v.table_column))]);
  const columns = dataset.columns.filter(column => selectedColumns.has(column));
  const indices = columns.map(column => indexes.get(column));
  const dateIndex = indexes.get(dataset.date_column), placeIndex = indexes.get(dataset.geo_id_column);
  const geographyIndex = indexes.get(dataset.geography_column), applicabilityIndex = indexes.get("applicable_variable_ids");
  const variableIndex = indexes.get(dataset.variable_id_column || (dataset.kind === "observations" ? "variable_id" : ""));
  const placeGeographies = geographyMap(dataset), rowGroups = new Map();
  for (const variable of variables) {
    if (!variable.row_identifier_column) continue;
    if (!rowGroups.has(variable.row_identifier_column)) rowGroups.set(variable.row_identifier_column, new Set());
    rowGroups.get(variable.row_identifier_column).add(String(variable.row_identifier_value));
  }
  const matchingRows = rows.filter(row => {
    const place = placeIndex === undefined ? "" : String(row[placeIndex] ?? "");
    if (filters.place && place !== filters.place) return false;
    const geography = geographyIndex === undefined ? (placeGeographies.get(place) || dataset.geography_type) : row[geographyIndex];
    if (filters.geography && String(geography ?? "") !== filters.geography) return false;
    if (variableIndex !== undefined && !selectedIds.has(String(row[variableIndex]))) return false;
    const date = String(row[dateIndex] ?? "").slice(0, 10);
    if (filters.start && (!date || date < filters.start)) return false;
    if (filters.end && (!date || date > filters.end)) return false;
    for (const [column, value] of Object.entries(filters.selectors || {})) {
      if (value && String(row[indexes.get(column)] ?? "") !== value) return false;
    }
    // Native scenario groups intersect; IDs within a group are alternatives.
    for (const [column, allowed] of rowGroups) if (!allowed.has(String(row[indexes.get(column)] ?? ""))) return false;
    if (dataset.id === "nine-constructions" && applicabilityIndex !== undefined) {
      if (!String(row[applicabilityIndex] ?? "").split("|").some(id => selectedIds.has(id))) return false;
    }
    return true;
  });
  return { columns, indices, rows: matchingRows, variables, fields };
}

export function csvLines(selection) {
  return [selection.columns.map(csvCell).join(","), ...selection.rows.map(row => selection.indices.map(index => csvCell(row[index])).join(","))];
}

export function matchingParts(dataset, filters = {}) {
  // Missing indexes never justify dropping a part. All selected rows are checked.
  const ids = filters.variableIds == null ? null : new Set(filters.variableIds);
  return dataset.parts.filter(part => {
    if (ids && part.variable_ids?.length && !part.variable_ids.some(id => ids.has(id))) return false;
    if (filters.place && part.geo_ids?.length && !part.geo_ids.includes(filters.place)) return false;
    if (filters.start && part.max_date && part.max_date < filters.start) return false;
    if (filters.end && part.min_date && part.min_date > filters.end) return false;
    for (const [column, value] of Object.entries(filters.selectors || {})) {
      const values = part.selector_values?.[column];
      if (value && values?.length && !values.includes(value)) return false;
    }
    return true;
  });
}

export async function* scanSelection(dataset, filters, loadPart, signal) {
  selectData(dataset, [], filters); // Reject invalid filters before fetching.
  const parts = matchingParts(dataset, filters);
  for (let index = 0; index < parts.length; index++) {
    if (signal?.aborted) throw new DOMException("Cancelled", "AbortError");
    const payload = await loadPart(parts[index], signal);
    if (signal?.aborted) throw new DOMException("Cancelled", "AbortError");
    yield { ...selectData(dataset, payload.rows, filters), partIndex: index, partCount: parts.length };
  }
}

export function seriesPoints(dataset, rows, { place, variable, rowType = "", start = "", end = "", selectors = {} }) {
  if (start && end && start > end) throw new Error("The start date must be on or before the end date.");
  const index = name => dataset.columns.indexOf(name);
  const dateIndex = index(dataset.date_column), valueIndex = index(variable.table_column);
  const frequencyIndex = index(dataset.frequency_column || "frequency");
  const actualSelectors = { ...selectors }; if (rowType) actualSelectors.row_type = rowType;
  const selected = selectData(dataset, rows, { variableIds: [variable.variable_id], place, start, end, selectors: actualSelectors });
  const defaultFrequency = dataset.default_frequency || (dataset.id?.endsWith("monthly") ? "monthly" : "unknown");
  const points = selected.rows.map(row => ({ date: String(row[dateIndex] ?? "").slice(0, 10), value: row[valueIndex], frequency: frequencyIndex < 0 ? defaultFrequency : row[frequencyIndex] }))
    .filter(point => point.date).sort((a, b) => a.date.localeCompare(b.date));
  if (points.some((point, i) => i > 0 && point.date === points[i - 1].date)) throw new Error("This selection has multiple rows on the same date. Choose a single source, vintage, scenario or regime in the filters above; the chart does not combine rows.");
  return points;
}

export function hasPeriodGap(before, after) {
  if (before.frequency !== after.frequency) return true;
  const frequency = String(after.frequency || "").toLowerCase();
  if (frequency === "daily" || frequency === "weekly") {
    const days = (Date.parse(after.date) - Date.parse(before.date)) / 86400000;
    return days !== (frequency === "daily" ? 1 : 7);
  }
  const months = date => Number(date.slice(0, 4)) * 12 + Number(date.slice(5, 7));
  const interval = { monthly: 1, quarterly: 3, annual: 12, yearly: 12 }[frequency];
  return !interval || months(after.date) - months(before.date) !== interval;
}

const CHART_SERIES_KEYS = ["regime_id", "from_regime_id", "to_regime_id"];
const ROW_TYPE_LABELS = { county_monthly: "County — Monthly", zip_monthly: "Postal ZIP — Monthly", zip_regime_quarterly: "Postal ZIP classification — Quarterly", zip_regime_summary_quarterly: "LA County ZIP summary — Quarterly", zip_regime_transition_quarterly: "LA County ZIP transitions — Quarterly" };

export function chartOptions(dataset, variableId, place = "", rowType = "", selectors = {}) {
  const series = (dataset.chart_series || []).filter(item => item.variable_id === variableId && item.numeric_count > 0);
  const unique = values => [...new Set(values)].sort();
  const placeIds = unique(series.map(item => item.place));
  const selectedPlace = placeIds.includes(place) ? place : "";
  const placeSeries = selectedPlace ? series.filter(item => item.place === selectedPlace) : series;
  const rowTypes = unique(placeSeries.map(item => item.row_type));
  const selectedRowType = rowTypes.includes(rowType) ? rowType : rowTypes.length === 1 ? rowTypes[0] : "";
  let matching = selectedPlace && selectedRowType ? placeSeries.filter(item => item.row_type === selectedRowType) : [];
  const requiredKeys = CHART_SERIES_KEYS.filter(key => matching.some(item => Object.hasOwn(item.selectors || {}, key)));
  const dimensions = [], selectedSelectors = {};
  let ready = Boolean(selectedPlace && selectedRowType);
  for (const key of requiredKeys) {
    const values = ready ? unique(matching.map(item => String(item.selectors[key]))) : [];
    const requested = String(selectors[key] ?? "");
    const value = values.includes(requested) ? requested : values.length === 1 ? values[0] : "";
    dimensions.push({ key, values, value });
    if (value) { selectedSelectors[key] = value; matching = matching.filter(item => String(item.selectors[key]) === value); }
    else ready = false;
  }
  const dates = ready ? matching.flatMap(item => [item.min_date, item.max_date]).filter(Boolean).sort() : [];
  return { placeIds, place: selectedPlace, rowTypes, rowType: selectedRowType, dimensions, selectors: selectedSelectors,
    geographies: unique(series.map(item => item.geography)), ready, numericCount: ready ? matching.reduce((sum, item) => sum + item.numeric_count, 0) : 0,
    minDate: dates[0] || "", maxDate: dates.at(-1) || "", hasNumericData: series.length > 0 };
}

if (typeof document !== "undefined") startBrowser();

function startBrowser() {
  const $ = id => document.getElementById(id), count = value => value.toLocaleString("en-US");
  let manifest, dataset, sources = [], selectedVariables = new Set(), controller, revision = 0, busy = false, activeOperation = "";
  const option = (value, label = value) => { const node = document.createElement("option"); node.value = value; node.textContent = label; return node; };
  const status = (text, waiting = false) => {
    $("status").textContent = text; $("status").classList.toggle("busy", waiting);
    if (activeOperation === "preview") { $("preview-status").textContent = text; $("preview-status").classList.toggle("busy", waiting); }
    if (activeOperation === "chart") { $("chart-status").textContent = text; $("chart-status").classList.toggle("busy", waiting); }
  };
  const showError = error => { $("error").hidden = false; $("error").textContent = error.message || String(error); };
  const clearError = () => { $("error").hidden = true; $("error").textContent = ""; };
  const choices = current => current.kind === "records" ? (current.fields || current.columns.map(name => ({ name }))).map(field => ({ key: field.name, label: field.label || field.name, category: field.field_role || "Source fields", unit: field.data_type || "", table_column: field.name })) : current.variables.map(variable => ({ ...variable, key: variable.variable_id }));
  function setBusy(value, operation = "") {
    busy = value; activeOperation = value ? operation : "";
    document.querySelectorAll("[data-control], #variables input").forEach(node => node.disabled = value);
    $("cancel").hidden = !value;
    $("preview-cancel").hidden = !value || operation !== "preview";
    $("chart-cancel").hidden = !value || operation !== "chart";
    $("preview-content").setAttribute("aria-busy", String(value && operation === "preview"));
    if (dataset && !dataset.geo_id_column) for (const id of ["place", "place-search", "chart-place", "draw-chart"]) $(id).disabled = true;
    if (dataset && !dataset.date_column) for (const id of ["start-date", "end-date"]) $(id).disabled = true;
    if (dataset && !(dataset.geography_options || []).length) $("geography").disabled = true;
    if (dataset?.id === "nine-constructions") updateChartAvailability();
  }
  function assetPath(path) {
    const url = new URL(path, document.baseURI);
    if (url.origin !== location.origin || !url.pathname.startsWith(new URL(".", document.baseURI).pathname)) throw new Error("The published catalog contains an invalid asset path.");
    return url;
  }
  async function getAsset(path, signal) {
    const response = await fetch(assetPath(path), { signal });
    if (!response.ok) throw new Error(`Could not load a published file (HTTP ${response.status}). Please retry.`);
    return response;
  }
  async function loadPart(part, signal, selectedDataset) {
    const response = await getAsset(part.path, signal), bytes = await response.arrayBuffer();
    const signature = new Uint8Array(bytes), compressed = signature[0] === 0x1f && signature[1] === 0x8b;
    const expected = compressed ? part.sha256 : part.payload_sha256;
    if (!expected) throw new Error("A data file is missing its integrity metadata.");
    const digest = [...new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))].map(x => x.toString(16).padStart(2, "0")).join("");
    if (digest !== expected) throw new Error("A data file failed its checksum check. Reload the site or contact its maintainer.");
    let stream = new Blob([bytes]).stream();
    if (compressed) {
      if (typeof DecompressionStream === "undefined") throw new Error("Use a current version of Chrome, Edge, Firefox or Safari to open these compressed files.");
      stream = stream.pipeThrough(new DecompressionStream("gzip"));
    }
    const payload = JSON.parse(await new Response(stream).text());
    if (JSON.stringify(payload.columns) !== JSON.stringify(selectedDataset.columns) || payload.rows.length !== part.row_count || payload.rows.some(row => row.length !== selectedDataset.columns.length)) throw new Error("A data file does not match the published catalog.");
    return payload;
  }
  function filters() {
    const selectors = {};
    document.querySelectorAll("#dimension-controls select").forEach(node => { if (node.value) selectors[node.dataset.column] = node.value; });
    return { ...(dataset.kind === "records" ? { fieldNames: [...selectedVariables] } : { variableIds: [...selectedVariables] }), place: $("place").value, geography: $("geography").value, start: $("start-date").value, end: $("end-date").value, selectors };
  }
  function clearPreview(message = "Filters changed. Select Preview data to update the table.") {
    $("preview-empty").hidden = false; $("preview-empty").textContent = message; $("table-wrap").hidden = true; $("result-count").textContent = "";
    $("table-head").replaceChildren(); $("table-body").replaceChildren();
    $("preview-caption").textContent = "The first 20 matching rows appear here.";
    $("preview-status").textContent = ""; $("preview-status").classList.remove("busy");
  }
  function setOptions(element, values, label, preserve = "") {
    element.replaceChildren(option("", label), ...values.map(value => typeof value === "string" ? option(value) : option(value.value, value.label)));
    if ([...element.options].some(item => item.value === preserve)) element.value = preserve;
  }
  function fillPlaces() {
    const selected = $("place").value, geo = $("geography").value, search = $("place-search").value.trim().toLowerCase();
    const places = (dataset.place_options || []).filter(place => !geo || place.geography === geo);
    setOptions($("place"), places.filter(place => [place.value, place.label].join(" ").toLowerCase().includes(search) || place.value === selected), "All places", selected);
    if (dataset.id !== "nine-constructions") setOptions($("chart-place"), places, "Choose a place", $("chart-place").value);
  }
  function variableSummary() {
    const total = new Set(choices(dataset).map(item => item.key)).size, noun = dataset.kind === "records" ? "source fields" : "variables";
    $("variable-summary").textContent = selectedVariables.size === total ? `All ${total} ${noun}` : `${selectedVariables.size} of ${total} ${noun} selected`;
    const parts = matchingParts(dataset, filters());
    const size = parts.reduce((sum, part) => sum + (part.compressed_bytes || 0), 0), decoded = parts.reduce((sum, part) => sum + (part.uncompressed_bytes || 0), 0);
    $("dataset-size").textContent = `${(size / 1048576).toFixed(1)} MB of compressed files (${(decoded / 1048576).toFixed(1)} MB before row filtering) match these filters. Files load only when you preview, chart or download.` + (decoded > 64 * 1048576 ? " Large CSV downloads retain the generated file in browser memory; narrower filters use less memory. Exports are never silently truncated." : "");
  }
  function renderVariables() {
    const search = $("variable-search").value.trim().toLowerCase(), groups = new Map(), seen = new Set(); $("variables").replaceChildren();
    for (const variable of choices(dataset)) {
      if (seen.has(variable.key)) continue; seen.add(variable.key);
      const category = variable.category || "Other variables";
      if (![variable.label, variable.key, category].join(" ").toLowerCase().includes(search)) continue;
      if (!groups.has(category)) { const group = document.createElement("fieldset"), legend = document.createElement("legend"); legend.textContent = category; group.append(legend); groups.set(category, group); $("variables").append(group); }
      const label = document.createElement("label"), checkbox = document.createElement("input"), text = document.createElement("span"), id = document.createElement("span");
      label.className = "variable-option"; checkbox.type = "checkbox"; checkbox.value = variable.key; checkbox.checked = selectedVariables.has(variable.key); checkbox.disabled = busy;
      text.textContent = variable.label || variable.key; id.textContent = `${variable.key} · ${variable.unit || "See definitions"}`; id.className = "variable-id"; text.append(id); label.append(checkbox, text); groups.get(category).append(label);
    }
    $("variable-empty").hidden = groups.size > 0; variableSummary();
  }
  function clearChart(message = "Choose a place and a measure, then select Draw chart.") {
    $("chart").replaceChildren(); $("chart").className = "chart empty"; $("chart").textContent = message; $("chart").setAttribute("aria-label", message); $("chart-caption").textContent = "";
    $("chart-status").textContent = ""; $("chart-status").classList.remove("busy");
  }
  function chartSelectors() {
    return Object.fromEntries(CHART_SERIES_KEYS.map(key => [key, $("chart-" + key).value]).filter(([, value]) => value));
  }
  function updateChartAvailability() {
    if (dataset?.id !== "nine-constructions") return;
    const variableId = $("chart-variable").value, previousPlace = $("chart-place").value;
    const state = chartOptions(dataset, variableId, previousPlace, $("chart-row-type").value, chartSelectors());
    const names = new Map((dataset.place_options || []).map(place => [place.value, place.label || place.value]));
    setOptions($("chart-place"), state.placeIds.map(value => ({ value, label: names.get(value) || value })), variableId ? "Choose an available place" : "Choose a measure first", state.place);
    setOptions($("chart-row-type"), state.rowTypes.map(value => ({ value, label: ROW_TYPE_LABELS[value] || value })), "Choose a row type", state.rowType);
    $("chart-place").disabled = busy || !state.placeIds.length;
    $("chart-row-type").disabled = busy || state.rowTypes.length <= 1;
    for (const key of CHART_SERIES_KEYS) {
      const dimension = state.dimensions.find(item => item.key === key), select = $("chart-" + key);
      $("chart-" + key + "-field").hidden = !dimension;
      setOptions(select, dimension?.values || [], "Choose " + ({regime_id:"a regime", from_regime_id:"a starting regime", to_regime_id:"a destination regime"}[key]), dimension?.value || "");
      select.disabled = busy || !dimension?.values.length || dimension.values.length === 1;
    }
    $("draw-chart").disabled = busy || !state.ready;
    const geographyNames = {county:"county", postal_zip:"postal ZIP", zcta:"Census ZCTA"};
    let note = !variableId ? "Choose a measure to see its available places and row types."
      : !state.hasNumericData ? "This measure has no numeric observations in the published chart coverage. Its original records remain available in the table and CSV."
      : `Available at ${state.geographies.map(value => geographyNames[value] || value).join(" and ")} level in ${count(state.placeIds.length)} ${state.placeIds.length === 1 ? "place" : "places"}. Only combinations with numeric observations are listed.`;
    if (previousPlace && !state.place) note = `${previousPlace} has no numeric observations for this measure. Choose one of the available places. ` + note;
    if (state.rowType.startsWith("zip_regime_summary") || state.rowType.startsWith("zip_regime_transition")) note += " These summarize Los Angeles County ZIPs; they are not observations for an individual ZIP.";
    if (state.ready) {
      note += ` Published numeric coverage: ${state.minDate} through ${state.maxDate} (${count(state.numericCount)} ${state.numericCount === 1 ? "observation" : "observations"}).`;
      if (state.numericCount === 1) note += " Only one numeric observation is available, so the chart will show a point rather than a trend.";
      if (($("start-date").value && $("start-date").value > state.maxDate) || ($("end-date").value && $("end-date").value < state.minDate)) note += " The date range above excludes this numeric coverage. Adjust the dates to draw this series.";
    } else if (state.place && state.rowType && state.dimensions.length) note += " Choose the regime options to identify one series; different regimes are not averaged.";
    $("chart-availability").textContent = note;
  }
  function renderSourceCredits() {
    const selected = sources.filter(source => (dataset.source_ids || []).includes(source.source_id));
    $("source-credits-list").replaceChildren(...selected.map(source => {
      const item = document.createElement("li"), label = [source.provider, source.dataset_name].filter(Boolean).join(" — ");
      let sourceUrl; try { sourceUrl = new URL(source.source_page_url); } catch {}
      if (sourceUrl && ["https:", "http:"].includes(sourceUrl.protocol)) { const link = document.createElement("a"); link.href = sourceUrl.href; link.target = "_blank"; link.rel = "noopener noreferrer"; link.textContent = label || source.source_id; item.append(link); }
      else item.textContent = label || source.source_id;
      if (source.license_or_use_notes) { const note = document.createElement("p"); note.textContent = source.license_or_use_notes; item.append(note); }
      return item;
    }));
    if (!selected.length) { const item = document.createElement("li"); item.textContent = "Consult the source credits download and dataset definitions for provider attribution and usage notes."; $("source-credits-list").append(item); }
  }
  function changeFilters() { clearError(); clearPreview(); clearChart(); variableSummary(); updateChartAvailability(); }
  function populateCatalog() {
    const search = $("dataset-search").value.toLowerCase().trim(), current = $("dataset").value;
    const visible = manifest.datasets.filter(item => [item.label, item.id].join(" ").toLowerCase().includes(search) || item.id === current);
    $("dataset").replaceChildren();
    for (const [kind, label] of [["observations", "Source observations and housing finance"], ["table", "Analytical panels and controls"], ["records", "Provider records and report evidence"]]) {
      const group = document.createElement("optgroup"); group.label = label;
      for (const item of visible.filter(item => (item.kind || "table") === kind)) group.append(option(item.id, item.label));
      if (group.children.length) $("dataset").append(group);
    }
    if (visible.some(item => item.id === current)) $("dataset").value = current;
    $("catalog-count").textContent = `${visible.length} of ${manifest.datasets.length} datasets shown. The current selection stays visible.`;
  }
  function chooseDataset() {
    controller?.abort(); revision++; dataset = manifest.datasets.find(item => item.id === $("dataset").value); clearError(); setBusy(false);
    selectedVariables = new Set(choices(dataset).map(item => item.key));
    // Large long tables start with an explicit, visible measure selection.
    if (dataset.kind === "observations" && dataset.row_count > 100000) selectedVariables = new Set([dataset.variables[0].variable_id]);
    for (const id of ["place-search", "variable-search", "start-date", "end-date"]) $(id).value = "";
    $("coverage").textContent = `${count(dataset.row_count)} published rows. ` + (dataset.date_column ? `${dataset.min_date || "Unknown first date"} through ${dataset.max_date || "Unknown last date"}. Date filter: ${dataset.date_column}.` : "Native period labels are retained; no observation-date filter is imposed.");
    $("dataset-notes").replaceChildren(...(dataset.notes || []).map(note => { const li = document.createElement("li"); li.textContent = note; return li; }));
    if (!dataset.geo_id_column && dataset.kind !== "records") { const li = document.createElement("li"); li.textContent = "This panel retains different provider geography identifiers for different measures. Use the provider-key filters and definitions; a single common-place chart is unavailable."; $("dataset-notes").append(li); }
    setOptions($("geography"), dataset.geography_options || [], "All geography types");
    $("place").replaceChildren(); $("chart-place").replaceChildren(); fillPlaces();
    $("dimension-controls").replaceChildren();
    for (const [index, selector] of (dataset.selectors || []).entries()) {
      const field = document.createElement("div"), label = document.createElement("label"), select = document.createElement("select"); field.className = "field"; select.id = `dimension-${index}`; select.dataset.column = selector.column; select.dataset.control = ""; label.htmlFor = select.id; label.textContent = selector.label || selector.column;
      setOptions(select, selector.values || [], "All"); select.addEventListener("change", changeFilters); field.append(label, select); $("dimension-controls").append(field);
    }
    $("dimensions").hidden = !(dataset.selectors || []).length;
    $("chart-variable").replaceChildren(option("", "Choose a measure"), ...(dataset.variables || []).map(variable => option(variable.variable_id, `${variable.label || variable.variable_id} (${variable.unit || "see definitions"})`)));
    $("chart-section").hidden = dataset.kind === "records";
    $("chart-instructions").textContent = dataset.id === "nine-constructions"
      ? "Choose a measure, then an available place and row type. Only the date range above applies here; table filters do not change this chart."
      : "Choose one measure and one place. Dates and source, vintage or scenario filters above apply; missing periods remain gaps.";
    $("chart-availability").hidden = dataset.id !== "nine-constructions";
    $("chart-availability").textContent = "";
    for (const key of CHART_SERIES_KEYS) { $("chart-" + key + "-field").hidden = true; $("chart-" + key).replaceChildren(); }
    $("variable-search-label").textContent = dataset.kind === "records" ? "Search source fields" : "Search variables";
    $("variable-search").placeholder = dataset.kind === "records" ? "Search by source field name" : "Search by name, ID or category";
    $("definitions").textContent = dataset.kind === "records" ? "Download field definitions" : "Download dataset definitions";
    const types = dataset.selectors?.find(item => item.column === "row_type")?.values || [];
    $("chart-row-type-field").hidden = !types.length; setOptions($("chart-row-type"), types, "Choose a row type");
    for (const [id, path] of [["definitions", dataset.definitions_path], ["provenance", dataset.provenance_path]]) { $(id).href = assetPath(path).href; $(id).download = path.split("/").at(-1); $(id).removeAttribute("aria-disabled"); }
    $("additional-metadata").replaceChildren(...(dataset.metadata_paths || []).map(item => { const li = document.createElement("li"), link = document.createElement("a"); link.href = assetPath(item.path).href; link.download = item.path.split("/").at(-1); link.textContent = item.label; li.append(link); return li; }));
    $("additional-metadata").hidden = !(dataset.metadata_paths || []).length;
    renderSourceCredits();
    renderVariables(); clearPreview("Select Preview data to inspect this dataset."); clearChart(); setBusy(false);
    status(selectedVariables.size === 1 && choices(dataset).length > 1 ? "One measure is selected to keep the first query small. Select additional variables or Select all for the complete published dataset." : "Dataset ready. Select your filters, then preview or download.");
  }
  async function runOperation(label, action, { operation = "", onFailure, selectedFilters: requestedFilters } = {}) {
    if (busy) return;
    const token = ++revision, current = dataset, selectedFilters = requestedFilters ?? filters(); controller = new AbortController(); const signal = controller.signal;
    clearError(); setBusy(true, operation); status(label, true);
    try { selectData(current, [], selectedFilters); await action(current, selectedFilters, signal, token); }
    catch (error) { if (token === revision) { if (onFailure) onFailure(error); else if (error.name === "AbortError") status("Cancelled. No partial download was created."); else { showError(error); status("The operation did not complete. Adjust the filters or retry."); } } }
    finally { if (token === revision) setBusy(false); }
  }
  async function* scan(current, selectedFilters, signal, label) {
    const parts = matchingParts(current, selectedFilters);
    for await (const batch of scanSelection(current, selectedFilters, (part, requestSignal) => loadPart(part, requestSignal, current), signal)) {
      status(`${label}: file ${batch.partIndex + 1} of ${parts.length}…`, true); yield batch;
      await new Promise(resolve => setTimeout(resolve, 0));
    }
  }
  function displayPreview(selected, total, state = "complete") {
    const complete = state === "complete";
    $("result-count").textContent = `${count(total)} matching rows${complete ? "" : " so far"}`;
    $("preview-caption").textContent = complete
      ? `Showing ${selected.rows.length} of ${count(total)} rows and ${selected.columns.length} columns. Downloads include every matching row.`
      : `Showing ${selected.rows.length} rows and ${selected.columns.length} columns. ${count(total)} matches found so far; the total count is incomplete. ` + (state === "loading" ? "More files are still loading." : "Run Preview data again to finish counting.");
    const heading = document.createElement("tr"); for (const column of selected.columns) { const th = document.createElement("th"); th.scope = "col"; th.textContent = column; heading.append(th); }
    $("table-head").replaceChildren(heading); $("table-body").replaceChildren();
    for (const row of selected.rows) { const tr = document.createElement("tr"); for (const index of selected.indices) { const td = document.createElement("td"), value = row[index]; td.textContent = value == null ? "—" : String(value); if (value == null) { td.className = "missing"; td.title = "Missing or inapplicable; exported as an empty CSV field."; } tr.append(td); } $("table-body").append(tr); }
    $("table-wrap").hidden = !total; $("preview-empty").hidden = Boolean(total);
    $("preview-empty").textContent = complete ? "No rows match these filters. Try a different place, date range or variable selection." : state === "loading" ? "Looking for matching rows in the remaining files…" : "The preview did not finish. Run Preview data again to retry.";
  }
  function preview() {
    if (busy) return;
    clearPreview("Loading matching data… The first rows will appear as soon as a file is ready.");
    $("preview-results").focus({ preventScroll: true });
    $("preview-results").scrollIntoView({ block: "start", behavior: "auto" });
    let selection, total = 0;
    return runOperation("Loading matching data…", async (current, selectedFilters, signal, token) => {
      selection = selectData(current, [], selectedFilters);
      for await (const batch of scan(current, selectedFilters, signal, "Counting matching rows")) {
        if (token !== revision) return;
        total += batch.rows.length;
        for (const row of batch.rows) { if (selection.rows.length >= 20) break; selection.rows.push(row); }
        displayPreview(selection, total, "loading");
        status(`Scanned ${batch.partIndex + 1} of ${batch.partCount} files: ${count(total)} matching rows so far…`, true);
      }
      if (token !== revision) return;
      displayPreview(selection, total); status(`Preview ready: ${count(total)} matching rows.`);
    }, { operation: "preview", onFailure: error => {
      if (selection) displayPreview(selection, total, "incomplete");
      else $("preview-empty").textContent = "The preview could not start. Adjust the filters above and try again.";
      const cancelled = error.name === "AbortError";
      if (!cancelled) showError(error);
      status(cancelled ? "Preview cancelled. The total count is incomplete; any rows shown are only a partial preview." : `Preview could not finish: ${error.message || String(error)} The total count is incomplete.`);
    } });
  }
  function downloadCsv() { return runOperation("Preparing selected CSV…", async (current, selectedFilters, signal, token) => {
    const selection = selectData(current, [], selectedFilters), chunks = [selection.columns.map(csvCell).join(",") + "\r\n"]; let total = 0;
    // Decoded source rows are discarded each iteration. Only the final output
    // is accumulated for the browser's cross-platform Blob download API.
    for await (const batch of scan(current, selectedFilters, signal, "Building complete CSV")) {
      total += batch.rows.length;
      for (let offset = 0; offset < batch.rows.length; offset += 3000) {
        if (signal.aborted) throw new DOMException("Cancelled", "AbortError");
        chunks.push(batch.rows.slice(offset, offset + 3000).map(row => batch.indices.map(index => csvCell(row[index])).join(",")).join("\r\n") + "\r\n");
        await new Promise(resolve => setTimeout(resolve, 0));
      }
      status(`Prepared ${count(total)} rows from ${batch.partIndex + 1} of ${batch.partCount} files…`, true);
    }
    if (token !== revision || signal.aborted) return;
    const url = URL.createObjectURL(new Blob(chunks, { type: "text/csv;charset=utf-8" })), anchor = document.createElement("a"); anchor.href = url; anchor.download = `${current.id}.csv`; anchor.click(); setTimeout(() => URL.revokeObjectURL(url), 10000);
    status(`Complete CSV prepared: ${count(total)} rows. Check your browser’s downloads.`);
  }); }
  function drawChart() {
    const place = $("chart-place").value, variable = dataset.variables.find(item => item.variable_id === $("chart-variable").value), rowType = $("chart-row-type").value;
    if (!place || !variable) { clearChart(); return; }
    const linked = dataset.id === "nine-constructions";
    const available = linked ? chartOptions(dataset, variable.variable_id, place, rowType, chartSelectors()) : null;
    if (linked && !available.ready) { clearChart("Choose a supported place, row type and any required regime options."); updateChartAvailability(); return; }
    const selectedFilters = linked
      ? { place, variableIds: [variable.variable_id], start: $("start-date").value, end: $("end-date").value, selectors: { ...available.selectors, row_type: available.rowType } }
      : { ...filters(), place, variableIds: [variable.variable_id], selectors: { ...filters().selectors, ...(rowType ? { row_type: rowType } : {}) } };
    clearChart("Loading the selected series…");
    return runOperation("Loading the selected series…", async (current, selectedFilters, signal, token) => {
      const chartRows = [];
      for await (const batch of scan(current, selectedFilters, signal, "Loading series")) for (const row of batch.rows) chartRows.push(row);
      if (token !== revision) return;
      const points = seriesPoints(current, chartRows, { place, variable, rowType, start: selectedFilters.start, end: selectedFilters.end, selectors: selectedFilters.selectors });
      const rendered = renderChart(points, place, variable);
      status(rendered ? "Chart ready. Each point is an existing observation." : "No numeric observations fall within the selected dates. Check the published coverage and date range.");
    }, { operation: "chart", selectedFilters, onFailure: error => {
      const message = error.name === "AbortError" ? "Chart loading cancelled. No partial chart is shown." : `Chart could not load: ${error.message || String(error)}`;
      clearChart(message); status(message);
      if (error.name !== "AbortError") showError(error);
    } });
  }
  function renderChart(points, place, variable) {
    const target = $("chart"); clearChart();
    const valid = points.filter(p => typeof p.value === "number" && Number.isFinite(p.value));
    if (!valid.length) { clearChart("No numeric observations for these dates and series filters. Check the available coverage above. Missing values are not filled; original values remain in the table and CSV."); return false; }
    const svgNS = "http://www.w3.org/2000/svg", node = (tag, attrs = {}, text = "") => { const el = document.createElementNS(svgNS, tag); Object.entries(attrs).forEach(([key, value]) => el.setAttribute(key, String(value))); if (text) el.textContent = text; return el; };
    const width = 1000, height = 330, left = 95, right = 24, top = 18, bottom = 42;
    const times = points.map(p => Date.parse(p.date + "T00:00:00Z")), minX = times[0], maxX = times.at(-1);
    let minY = valid.reduce((minimum, point) => Math.min(minimum, point.value), Infinity), maxY = valid.reduce((maximum, point) => Math.max(maximum, point.value), -Infinity);
    const pad = (maxY - minY || Math.abs(minY) || 1) * .08; minY -= pad; maxY += pad;
    const x = time => left + (time - minX) / (maxX - minX || 1) * (width - left - right), y = value => top + (maxY - value) / (maxY - minY) * (height - top - bottom);
    const svg = node("svg", { viewBox: `0 0 ${width} ${height}`, role: "presentation" });
    for (let i = 0; i <= 4; i++) { const value = minY + (maxY - minY) * i / 4, py = y(value); svg.append(node("line", { x1: left, x2: width - right, y1: py, y2: py, stroke: "#e2eaea" })); svg.append(node("text", { x: left - 12, y: py + 4, "text-anchor": "end" }, value.toLocaleString("en-US", { maximumFractionDigits: 2, notation: Math.abs(value) >= 1e6 ? "compact" : "standard" }))); }
    for (const [date, time, anchor] of [[points[0].date, minX, "start"], [points.at(-1).date, maxX, "end"]]) svg.append(node("text", { x: x(time), y: height - 12, "text-anchor": anchor }, date));
    let path = "", previous = null;
    points.forEach((point, index) => {
      if (typeof point.value !== "number" || !Number.isFinite(point.value)) { previous = null; return; }
      const px = x(times[index]), py = y(point.value), connected = previous && !hasPeriodGap(previous, point);
      path += `${connected ? "L" : "M"}${px.toFixed(2)},${py.toFixed(2)} `;
      const circle = node("circle", { cx: px, cy: py, r: 2.4, fill: "#176957" }); circle.append(node("title", {}, `${point.date}: ${point.value} ${variable.unit || ""}`)); svg.append(circle); previous = point;
    });
    svg.append(node("path", { d: path, fill: "none", stroke: "#176957", "stroke-width": 2 })); target.className = "chart"; target.replaceChildren(svg);
    const caption = `${variable.label || variable.variable_id} · ${place} · ${variable.unit || "See definitions"}. ${count(valid.length)} numeric ${valid.length === 1 ? "observation" : "observations"}. ` + (valid.length === 1 ? "Only one numeric observation is available for this selection; no trend can be drawn. " : "") + "Lines connect adjacent known periods only; native periods, vintages and overlapping windows are not converted or combined.";
    $("chart-caption").textContent = caption; target.setAttribute("aria-label", caption);
    return true;
  }
  $("filters").addEventListener("submit", event => { event.preventDefault(); preview(); });
  $("dataset-search").addEventListener("input", populateCatalog); $("dataset").addEventListener("change", chooseDataset);
  $("place-search").addEventListener("input", fillPlaces); $("variable-search").addEventListener("input", renderVariables);
  $("variables").addEventListener("change", event => { const input = event.target; if (input.type !== "checkbox") return; input.checked ? selectedVariables.add(input.value) : selectedVariables.delete(input.value); changeFilters(); });
  $("select-all").addEventListener("click", () => { selectedVariables = new Set(choices(dataset).map(item => item.key)); renderVariables(); changeFilters(); });
  $("select-none").addEventListener("click", () => { selectedVariables.clear(); renderVariables(); changeFilters(); });
  $("geography").addEventListener("change", () => { $("place").value = ""; fillPlaces(); changeFilters(); });
  $("place").addEventListener("change", () => { if (dataset.id !== "nine-constructions" && $("place").value) $("chart-place").value = $("place").value; changeFilters(); });
  for (const id of ["start-date", "end-date"]) $(id).addEventListener("change", changeFilters);
  for (const id of ["chart-place", "chart-variable", "chart-row-type", ...CHART_SERIES_KEYS.map(key => "chart-" + key)]) $(id).addEventListener("change", () => { clearChart(); updateChartAvailability(); });
  $("download").addEventListener("click", downloadCsv); $("draw-chart").addEventListener("click", drawChart);
  $("cancel").addEventListener("click", () => controller?.abort());
  $("preview-cancel").addEventListener("click", () => controller?.abort());
  $("chart-cancel").addEventListener("click", () => controller?.abort());
  $("reset").addEventListener("click", () => { chooseDataset(); selectedVariables = new Set(choices(dataset).map(item => item.key)); renderVariables(); status("All fields selected and filters cleared."); });
  (async () => {
    try {
      manifest = await (await getAsset("manifest.json")).json();
      if (manifest.schema_version !== 2 || !Array.isArray(manifest.datasets) || !manifest.datasets.length) throw new Error("The published catalog is empty or uses an unsupported format.");
      $("scope").textContent = manifest.description || "Eligible datasets from the working project.";
      $("build-date").textContent = `Build generated: ${manifest.built_at}. Coverage varies by dataset and variable.`;
      $("exclusions").textContent = (manifest.exclusions || []).map(item => typeof item === "string" ? item : JSON.stringify(item)).join(" ");
      if (manifest.sources_path) {
        $("source-credits-file").href = assetPath(manifest.sources_path).href; $("source-credits-file").download = "source-credits.json"; $("source-credits-file").removeAttribute("aria-disabled");
        try { sources = (await (await getAsset(manifest.sources_path)).json()).sources || []; } catch { sources = []; }
      }
      populateCatalog(); $("dataset").disabled = false; $("dataset-search").disabled = false;
      const requested = new URLSearchParams(location.search).get("dataset") || "county-monthly"; if (manifest.datasets.some(item => item.id === requested)) $("dataset").value = requested;
      chooseDataset();
    } catch (error) { showError(error); status("The published catalog could not be loaded. Please reload or contact the maintainer."); }
  })();
}
