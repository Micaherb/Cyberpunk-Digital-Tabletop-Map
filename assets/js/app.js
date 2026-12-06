(() => {
  "use strict";

  const LEGACY_STORAGE_KEY = "night-city-map-local-v2";
  const PREFERENCES_KEY = "night-city-map-preferences-v1";
  const MAP_ID = 115;
  const $ = selector => document.querySelector(selector);
  const legacyState = loadJson(LEGACY_STORAGE_KEY, {});
  const preferences = loadJson(PREFERENCES_KEY, { hiddenTypes: [], layer: "map" });
  const legacyProgressFilter = preferences.progressFilter === "found" ? "important" : null;
  const progressFilter = legacyProgressFilter || preferences.progressFilter;
  const savedProgressFilter = ["all", "highlight-important", "important"].includes(progressFilter)
    ? progressFilter
    : "highlight-important";
  const legacyLayer = Number(preferences.layer) === 1 ? "satellite" : "map";
  const savedLayer = ["map", "satellite", "hdSatellite"].includes(preferences.layer) ? preferences.layer : legacyLayer;
  const state = { custom: [], hiddenTypes: preferences.hiddenTypes || [], progressFilter: savedProgressFilter, layer: savedLayer };
  const elements = {
    sidebar: $("#sidebar"), filters: $("#filters"), search: $("#searchInput"), details: $("#details"),
    progressFilters: [...document.querySelectorAll("[data-progress-filter]")],
    visibleLabel: $("#visibleLabel"), addHint: $("#addHint"), toast: $("#toast")
  };

  let data;
  let locationDetails = {};
  let baseMarkers = new Map();
  let baseLocationDetails = {};
  let markerOverrides = new Map();
  let map;
  let basemapProviders;
  let activeBasemap;
  let regionLayer;
  let displayLayer;
  let detailPopup;
  let focusRequest = 0;
  let typeBySlug = new Map();
  let entries = [];
  let filteredEntries = [];
  let displayedEntries = new Map();
  let entryById = new Map();
  let entryBySlug = new Map();
  let activeTypes = new Set();
  let important = new Set();
  let completed = new Set();
  let hidden = new Set();
  let hiddenOverrides = new Map();
  let adminMode = false;
  let adminPassword = "";
  let selectedId = null;
  let addMode = false;
  let toastTimer;

  function loadJson(key, fallback) {
    try {
      return { ...fallback, ...JSON.parse(localStorage.getItem(key) || "{}") };
    } catch {
      return fallback;
    }
  }

  function savePreferences() {
    state.hiddenTypes = [...typeBySlug.keys()].filter(slug => !typeBySlug.get(slug).isParent && !activeTypes.has(slug));
    localStorage.setItem(PREFERENCES_KEY, JSON.stringify({ hiddenTypes: state.hiddenTypes, progressFilter: state.progressFilter, layer: state.layer }));
  }

  function defaultHiddenMap(customMarkers = state.custom) {
    const defaults = Object.fromEntries([...baseMarkers].map(([slug, marker]) => [slug, marker.defaultHidden === true]));
    for (const marker of customMarkers) {
      if (marker?.id) defaults[String(marker.id)] = false;
    }
    return defaults;
  }

  function applyMapState(mapState) {
    important = new Set(Object.keys(mapState.important || {}));
    completed = new Set(Object.keys(mapState.completed || {}));
    const savedOverrides = mapState.hiddenOverrides;
    if (savedOverrides && typeof savedOverrides === "object" && !Array.isArray(savedOverrides)) {
      hiddenOverrides = new Map(Object.entries(savedOverrides).map(([slug, value]) => {
        if (typeof value !== "boolean") throw new Error(`Invalid hidden override for marker ${slug}`);
        return [slug, value];
      }));
    } else {
      hiddenOverrides = new Map(Object.keys(mapState.hidden || {}).map(slug => [slug, true]));
    }
    hidden = new Set([...baseMarkers]
      .filter(([, marker]) => marker.defaultHidden === true)
      .map(([slug]) => slug));
    for (const [slug, isHidden] of hiddenOverrides) {
      if (isHidden) hidden.add(slug);
      else hidden.delete(slug);
    }
  }

  async function apiFetch(path, options = {}) {
    const response = await fetch(path, {
      ...options,
      headers: { "Content-Type": "application/json", ...(options.headers || {}) }
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.error || `API request failed (${response.status})`);
    return payload;
  }

  function progressKey(item) {
    return String(item.custom ? item.id : item.slug);
  }

  function isJobActivityItem(item) {
    if (!item || item.custom) return false;
    const type = typeBySlug.get(item.type);
    return typeBySlug.get(type?.parent)?.name === "Jobs & Activities";
  }

  function showToast(text) {
    clearTimeout(toastTimer);
    elements.toast.textContent = text;
    elements.toast.classList.add("show");
    toastTimer = setTimeout(() => elements.toast.classList.remove("show"), 2200);
  }

  function setAdminMode(enabled) {
    adminMode = enabled;
    if (!enabled) adminPassword = "";
    const adminButton = $("#adminButton");
    adminButton.setAttribute("aria-pressed", String(adminMode));
    adminButton.setAttribute("aria-label", adminMode ? "Disable admin mode" : "Enable admin mode");
    adminButton.title = adminMode ? "Admin mode enabled" : "Enable admin mode";
    $("#hiddenFilterButton").hidden = !adminMode;
    $("#dataButton").hidden = !adminMode;
    if (!adminMode && $("#dataDialog").open) $("#dataDialog").close();
    if (!adminMode && state.progressFilter === "hidden") {
      state.progressFilter = "highlight-important";
      savePreferences();
      const selectedItem = getItem(selectedId);
      if (selectedItem && !selectedItem.custom && hidden.has(progressKey(selectedItem))) closeDetails();
    }

    const defaultSlug = $("#defaultSlug").value;
    const isDefault = Boolean(defaultSlug);
    $("#customName").readOnly = isDefault && !adminMode;
    $("#customType").disabled = isDefault && !adminMode;
    $("#customNotes").readOnly = false;
    $("#markerSaveButton").hidden = false;
    refreshMap();
  }

  function openAdminDialog() {
    $("#adminPassword").value = "";
    $("#adminCurrentPassword").value = "";
    $("#adminNewPassword").value = "";
    $("#adminError").textContent = "";
    $("#adminError").hidden = true;
    $("#adminPassword").closest("label").hidden = adminMode;
    $("#adminPassword").required = !adminMode;
    $("#adminCurrentPassword").closest("label").hidden = !adminMode;
    $("#adminCurrentPassword").required = adminMode;
    $("#adminNewPassword").closest("label").hidden = !adminMode;
    $("#adminNewPassword").required = adminMode;
    $("#adminSubmitButton").hidden = adminMode;
    $("#adminPasswordChangeButton").hidden = !adminMode;
    $("#disableAdminButton").hidden = !adminMode;
    $("#adminDialog").showModal();
    setTimeout(() => $(adminMode ? "#adminCurrentPassword" : "#adminPassword").focus(), 0);
  }

  function applyMarkerSpriteMetadata() {
    const width = Number(data.map.markerSpriteWidth) || 231;
    const height = Number(data.map.markerSpriteHeight) || 289;
    const sidebarScale = 25 / 33;
    const rootStyle = document.documentElement.style;
    rootStyle.setProperty("--marker-sprite-width", `${width}px`);
    rootStyle.setProperty("--marker-sprite-height", `${height}px`);
    rootStyle.setProperty("--sidebar-marker-sprite-width", `${width * sidebarScale}px`);
    rootStyle.setProperty("--sidebar-marker-sprite-height", `${height * sidebarScale}px`);
  }

  function pinHtml(type, isDimmed = false, isImportant = false, isCompleted = false) {
    const classes = [
      isDimmed && !isCompleted && "not-important",
      isImportant && "is-important",
      isCompleted && "is-complete"
    ].filter(Boolean).join(" ");
    if (!type?.icon) return `<div class="custom-pin ${classes}">+</div>`;
    return `<div class="map-pin ${classes}" style="background-position:-${type.icon.offsetX}px -${type.icon.offsetY}px"></div>`;
  }

  function markerIcon(item) {
    const type = typeBySlug.get(item.type);
    const key = progressKey(item);
    const isImportant = important.has(key);
    const isCompleted = isJobActivityItem(item) && completed.has(key);
    const isDimmed = state.progressFilter === "highlight-important" && !isImportant && !isCompleted;
    if (!type?.icon) {
      return L.divIcon({ className: "", html: pinHtml(null, isDimmed, isImportant, isCompleted), iconSize: [30, 39], iconAnchor: [15, 39] });
    }
    return L.divIcon({
      className: "",
      html: pinHtml(type, isDimmed, isImportant, isCompleted),
      iconSize: [type.icon.width, type.icon.height],
      iconAnchor: [type.icon.anchorX ?? type.icon.width / 2, type.icon.anchorY ?? type.icon.height]
    });
  }

  function sidebarIcon(type) {
    if (!type?.icon) return `<span class="custom-pin" style="transform:scale(.62);transform-origin:center">+</span>`;
    const scale = 25 / 33;
    return `<span class="sprite" style="background-position:-${(type.icon.offsetX * scale).toFixed(2)}px -${(type.icon.offsetY * scale).toFixed(2)}px"></span>`;
  }

  function createEntry(item) {
    const marker = L.marker([item.lat, item.lng], { icon: markerIcon(item), title: item.name, riseOnHover: true });
    marker.on("click", () => {
      focusRequest += 1;
      map.stop();
      openDetails(item.id);
    });
    return { item, marker };
  }

  function normalizeCustomMarkers(markers) {
    const defaultType = data.types.find(type => !type.isParent);
    if (!defaultType) throw new Error("Map data has no marker categories");
    const categorySlugs = new Set(data.types.filter(type => !type.isParent).map(type => type.slug));
    return markers.map(item => ({
      ...item,
      type: categorySlugs.has(item.type) ? item.type : defaultType.slug,
      custom: true
    }));
  }

  function applyMarkerOverrides() {
    data.markers = [...baseMarkers.values()].map(marker => {
      const override = markerOverrides.get(String(marker.slug));
      const overrideType = override && typeBySlug.get(override.type);
      if (!override) return marker;
      return {
        ...marker,
        name: override.name,
        type: overrideType && !overrideType.isParent ? override.type : marker.type
      };
    });
    locationDetails = { ...baseLocationDetails };
    for (const [locationId, override] of markerOverrides) {
      locationDetails[locationId] = {
        ...(baseLocationDetails[locationId] || {}),
        description: override.description
      };
    }
  }

  function refreshEntries() {
    if (displayLayer) displayLayer.clearLayers();
    displayedEntries = new Map();
    entries = [...data.markers, ...state.custom].map(createEntry);
    entryById = new Map(entries.map(entry => [String(entry.item.id), entry]));
    entryBySlug = new Map(entries.filter(entry => !entry.item.custom).map(entry => [String(entry.item.slug), entry]));
  }

  function refreshMap() {
    refreshEntries();
    renderFilters();
    renderMarkers();
    if (selectedId !== null) openDetails(selectedId);
  }

  function markdownLinks(value = "") {
    const source = String(value);
    const links = [];
    for (let start = 0; start < source.length; start += 1) {
      if (source[start] !== "[" || source[start - 1] === "\\") continue;

      let bracketDepth = 1;
      let labelEnd = -1;
      for (let cursor = start + 1; cursor < source.length; cursor += 1) {
        if (source[cursor] === "\\") {
          cursor += 1;
        } else if (source[cursor] === "[") {
          bracketDepth += 1;
        } else if (source[cursor] === "]") {
          bracketDepth -= 1;
          if (bracketDepth === 0) {
            labelEnd = cursor;
            break;
          }
        }
      }
      if (labelEnd < 0 || source[labelEnd + 1] !== "(") continue;

      let parenthesisDepth = 1;
      let urlEnd = -1;
      for (let cursor = labelEnd + 2; cursor < source.length; cursor += 1) {
        if (source[cursor] === "\\") {
          cursor += 1;
        } else if (source[cursor] === "(") {
          parenthesisDepth += 1;
        } else if (source[cursor] === ")") {
          parenthesisDepth -= 1;
          if (parenthesisDepth === 0) {
            urlEnd = cursor;
            break;
          }
        }
      }
      if (urlEnd < 0) continue;

      const url = source.slice(labelEnd + 2, urlEnd).trim();
      if (!url || /\s/.test(url)) continue;
      links.push({ start, end: urlEnd + 1, label: source.slice(start + 1, labelEnd), url });
      start = urlEnd;
    }
    return links;
  }

  function markerReferenceFromUrl(url) {
    const defaultMatch = String(url).match(/^nc:(\d+)$/);
    if (defaultMatch) return { kind: "default", id: defaultMatch[1] };
    const customMatch = String(url).match(/^nc:c:(.+)$/);
    if (customMatch) {
      try {
        return { kind: "custom", id: decodeURIComponent(customMatch[1]) };
      } catch {
        return null;
      }
    }
    const legacyMatch = String(url).match(/[?&]locationIds?=(\d+)/);
    return legacyMatch ? { kind: "default", id: legacyMatch[1] } : null;
  }

  function markerForReference(reference) {
    if (!reference) return null;
    if (reference.kind === "default") return entryBySlug.get(reference.id)?.item || null;
    const item = entryById.get(reference.id)?.item;
    return item?.custom ? item : null;
  }

  function canShowMarkerLink(item) {
    return Boolean(item && (adminMode || item.custom || !hidden.has(progressKey(item))));
  }

  function relatedMarkerReferences(markdown = "") {
    const references = new Map();
    for (const rawLine of String(markdown).replaceAll("\r", "").split("\n")) {
      const bullet = rawLine.match(/^\s*[-*]\s+(.+)$/);
      if (!bullet) continue;
      for (const link of markdownLinks(bullet[1])) {
        const reference = markerReferenceFromUrl(link.url);
        if (reference) references.set(`${reference.kind}:${reference.id}`, reference);
      }
    }
    return [...references.values()];
  }

  function hasHiddenJobActivityLink(line) {
    return markdownLinks(line).some(link => {
      const item = markerForReference(markerReferenceFromUrl(link.url));
      return isJobActivityItem(item) && !canShowMarkerLink(item);
    });
  }

  function isVisible(item, query) {
    if (!activeTypes.has(item.type)) return false;
    const isImportant = important.has(progressKey(item));
    const isHidden = !item.custom && hidden.has(progressKey(item));
    if (state.progressFilter === "important" && !isImportant) return false;
    if (state.progressFilter === "hidden" ? !isHidden : isHidden) return false;
    if (!query) return true;
    const typeName = typeBySlug.get(item.type)?.name || "Custom";
    return `${item.name} ${typeName} ${item.notes || ""}`.toLocaleLowerCase("en").includes(query);
  }

  function renderMarkers() {
    const query = elements.search.value.trim().toLocaleLowerCase("en");
    filteredEntries = entries.filter(entry => isVisible(entry.item, query));
    for (const entry of filteredEntries) {
      entry.marker.setIcon(markerIcon(entry.item));
    }
    renderViewportMarkers();
    elements.visibleLabel.textContent = `${filteredEntries.length.toLocaleString("en-US")} locations`;
    renderImportanceFilter();
  }

  function renderViewportMarkers() {
    if (!map || !displayLayer) return;
    const bufferedBounds = map.getBounds().pad(0.1);
    const desiredEntries = new Map();
    for (const entry of filteredEntries) {
      if (bufferedBounds.contains(entry.marker.getLatLng()) || String(entry.item.id) === String(selectedId)) {
        desiredEntries.set(String(entry.item.id), entry);
      }
    }
    for (const [id, entry] of displayedEntries) {
      const desired = desiredEntries.get(id);
      if (!desired || desired.marker !== entry.marker) displayLayer.removeLayer(entry.marker);
    }
    for (const [id, entry] of desiredEntries) {
      const current = displayedEntries.get(id);
      if (!current || current.marker !== entry.marker) displayLayer.addLayer(entry.marker);
    }
    displayedEntries = desiredEntries;
  }

  function safeCssColor(value, fallback) {
    return /^#[0-9a-f]{3,8}$/i.test(value || "") ? value : fallback;
  }

  function renderRegions() {
    if (!regionLayer) return;
    regionLayer.clearLayers();
    const regions = data.regions || [];
    const parentIds = new Set(regions.map(region => region.parentId).filter(id => id !== null && id !== undefined));
    const showSubregions = map.getZoom() >= (data.map.regionDetailZoom || 13);
    const visibleRegions = regions.filter(region => showSubregions
      ? region.parentId !== null && region.parentId !== undefined || !parentIds.has(region.id)
      : region.parentId === null || region.parentId === undefined);
    const labels = [];

    for (const region of visibleRegions) {
      const isSubregion = region.parentId !== null && region.parentId !== undefined;
      const color = safeCssColor(region.color, "#fcee0a");
      const geometryLayer = L.geoJSON({ type: "FeatureCollection", features: region.features || [] }, {
        pane: "regionBorders",
        interactive: false,
        style: {
          color,
          weight: isSubregion ? 1.5 : 2,
          opacity: 0.92,
          fill: false,
          lineCap: "round",
          lineJoin: "round"
        }
      }).addTo(regionLayer);
      const bounds = geometryLayer.getBounds();
      if (!bounds.isValid()) continue;
      const center = region.center
        ? L.latLng(region.center.lat, region.center.lng)
        : bounds.getCenter();
      labels.push({ region, center, isSubregion });
    }

    for (const { region, center, isSubregion } of labels) {
      const color = safeCssColor(region.textColor, "#eeeddf");
      const halo = safeCssColor(region.haloColor, "#111318");
      const size = isSubregion
        ? Math.min(17, 12 + Math.max(0, map.getZoom() - 13))
        : Math.min(18, 11 + Math.max(0, map.getZoom() - 10) * 2);
      const icon = L.divIcon({
        className: "region-label-icon",
        html: `<span class="region-label ${isSubregion ? "is-subregion" : "is-region"}" style="--region-label-color:${color};--region-label-halo:${halo};--region-label-size:${size}px">${escapeHtml(region.name.toLocaleUpperCase("en-US"))}</span>`,
        iconSize: [240, 72],
        iconAnchor: [120, 36]
      });
      L.marker(center, { icon, pane: "regionLabels", interactive: false, keyboard: false }).addTo(regionLayer);
    }
  }

  function renderImportanceFilter() {
    elements.progressFilters.forEach(button => {
      const isActive = button.dataset.progressFilter === state.progressFilter;
      button.classList.toggle("active", isActive);
      button.setAttribute("aria-pressed", String(isActive));
    });
  }

  function renderFilters() {
    const parentTypes = data.types.filter(type => type.isParent);
    const orphanTypes = data.types.filter(type => !type.isParent && !type.parent);
    const groups = parentTypes.map(parent => ({ parent, children: parent.childTypes.map(slug => typeBySlug.get(slug)).filter(Boolean) }));
    if (orphanTypes.length) groups.push({ parent: { slug: "other-local", name: "Other", isParent: true }, children: orphanTypes });
    const markerCounts = new Map();
    const addMarkerCount = type => markerCounts.set(type, (markerCounts.get(type) || 0) + 1);
    for (const item of data.markers) {
      if (!adminMode && hidden.has(String(item.slug))) continue;
      addMarkerCount(item.type);
    }
    for (const item of state.custom) addMarkerCount(item.type);
    const countForType = type => markerCounts.get(type.slug) || 0;

    elements.filters.innerHTML = groups.map((group, groupIndex) => {
      const total = group.children.reduce((sum, type) => sum + countForType(type), 0);
      return `<section class="filter-group ${groupIndex > 2 ? "collapsed" : ""}" data-group="${group.parent.slug}">
        <button class="group-button" type="button"><span class="group-chevron">▾</span><span>${escapeHtml(group.parent.name)}</span><span class="group-count">${total.toLocaleString("en-US")}</span></button>
        <div class="group-children">${group.children.map(type => `<label class="filter-row">
          <input type="checkbox" value="${type.slug}" ${activeTypes.has(type.slug) ? "checked" : ""} />
          ${sidebarIcon(type)}<span class="filter-name">${escapeHtml(type.name)}</span><span class="filter-count">${countForType(type).toLocaleString("en-US")}</span>
        </label>`).join("")}</div>
      </section>`;
    }).join("");

    elements.filters.querySelectorAll(".group-button").forEach(button => button.addEventListener("click", () => button.closest(".filter-group").classList.toggle("collapsed")));
    elements.filters.querySelectorAll("input[type=checkbox]").forEach(input => input.addEventListener("change", () => {
      if (input.checked) activeTypes.add(input.value); else activeTypes.delete(input.value);
      savePreferences(); renderMarkers();
    }));
  }

  function escapeHtml(value = "") {
    const span = document.createElement("span");
    span.textContent = String(value);
    return span.innerHTML;
  }

  function escapeAttribute(value = "") {
    return escapeHtml(value).replaceAll('"', "&quot;").replaceAll("'", "&#39;");
  }

  function renderTextMarkdown(value = "") {
    const pattern = /\*\*([^*]+)\*\*|_([^_\n]+)_|\*([^*\n]+)\*/g;
    let html = "";
    let cursor = 0;
    for (const match of value.matchAll(pattern)) {
      html += escapeHtml(value.slice(cursor, match.index));
      if (match[1] !== undefined) {
        html += `<strong>${escapeHtml(match[1])}</strong>`;
      } else {
        html += `<em>${escapeHtml(match[2] ?? match[3])}</em>`;
      }
      cursor = match.index + match[0].length;
    }
    return html + escapeHtml(value.slice(cursor));
  }

  function renderInlineMarkdown(value, { locationControls = false } = {}) {
    let html = "";
    let cursor = 0;
    for (const link of markdownLinks(value)) {
      html += renderTextMarkdown(value.slice(cursor, link.start));
      const label = escapeHtml(link.label);
      const labelAttribute = escapeAttribute(link.label);
      const reference = markerReferenceFromUrl(link.url);
      if (reference) {
        const relatedItem = markerForReference(reference);
        if (!canShowMarkerLink(relatedItem)) {
          html += label;
        } else if (locationControls) {
          const isCollected = important.has(progressKey(relatedItem));
          const markerUrl = escapeAttribute(link.url);
          html += `<span class="location-reference">
            <button type="button" class="location-link location-link-card" data-marker-url="${markerUrl}">${label}</button>
            <button type="button" class="location-collected-toggle ${isCollected ? "is-collected" : ""}" data-collected-marker-url="${markerUrl}" aria-pressed="${isCollected}" aria-label="${isCollected ? "Remove collected mark from" : "Mark as collected:"} ${labelAttribute}">
              <span class="location-collected-icon" aria-hidden="true">${isCollected ? "✓" : "○"}</span>
              <span>${isCollected ? "Collected" : "Missing"}</span>
            </button>
          </span>`;
        } else {
          html += `<button type="button" class="location-link" data-marker-url="${escapeAttribute(link.url)}">${label}</button>`;
        }
      } else {
        try {
          const url = new URL(link.url, window.location.origin);
          html += ["http:", "https:"].includes(url.protocol)
            ? `<a href="${escapeAttribute(url.href)}" target="_blank" rel="noopener noreferrer">${label}</a>`
            : label;
        } catch {
          html += label;
        }
      }
      cursor = link.end;
    }
    return html + renderTextMarkdown(value.slice(cursor));
  }

  function renderMarkdown(markdown = "", { hideHiddenJobActivityLines = false } = {}) {
    const lines = String(markdown).replaceAll("\r", "").split("\n");
    const output = [];
    let paragraph = [];
    let list = [];
    const flushParagraph = () => {
      if (!paragraph.length) return;
      output.push(`<p>${paragraph.map(renderInlineMarkdown).join("<br>")}</p>`);
      paragraph = [];
    };
    const flushList = () => {
      if (!list.length) return;
      output.push(`<ul>${list.map(item => `<li>${renderInlineMarkdown(item, { locationControls: true })}</li>`).join("")}</ul>`);
      list = [];
    };
    for (const rawLine of lines) {
      if (hideHiddenJobActivityLines && hasHiddenJobActivityLink(rawLine)) continue;
      const bullet = rawLine.match(/^\s*[-*]\s+(.+)$/);
      if (bullet) {
        flushParagraph();
        list.push(bullet[1]);
      } else if (!rawLine.trim()) {
        flushParagraph();
        flushList();
      } else {
        flushList();
        paragraph.push(rawLine.trim());
      }
    }
    flushParagraph();
    flushList();
    return output.join("");
  }

  function renderRelatedSummary(description = "") {
    const summary = elements.details.querySelector("#detailRelatedSummary");
    const relatedItems = relatedMarkerReferences(description)
      .map(markerForReference)
      .filter(canShowMarkerLink);
    if (!relatedItems.length) {
      summary.hidden = true;
      summary.innerHTML = "";
      return;
    }
    const collected = relatedItems.filter(item => important.has(progressKey(item))).length;
    const percent = collected / relatedItems.length * 100;
    summary.hidden = false;
    summary.innerHTML = `<div class="detail-related-heading"><span>Related progress</span><strong>${collected} / ${relatedItems.length} collected</strong></div>
      <div class="detail-related-track" role="progressbar" aria-label="Related item progress" aria-valuemin="0" aria-valuemax="${relatedItems.length}" aria-valuenow="${collected}"><span style="width:${percent}%"></span></div>`;
  }

  function getItem(id) {
    return entryById.get(String(id))?.item;
  }

  function focusLocation(markerUrl) {
    const item = markerForReference(markerReferenceFromUrl(markerUrl));
    if (!item || !canShowMarkerLink(item)) {
      showToast("That marker is not available");
      return;
    }
    const entry = entryById.get(String(item.id));

    let filtersChanged = false;
    if (!activeTypes.has(entry.item.type)) {
      activeTypes.add(entry.item.type);
      filtersChanged = true;
    }
    const entryIsHidden = !entry.item.custom && hidden.has(progressKey(entry.item));
    const entryIsImportant = important.has(progressKey(entry.item));
    if (entryIsHidden && state.progressFilter !== "hidden") {
      state.progressFilter = "hidden";
      filtersChanged = true;
    }
    const hiddenByProgress = (state.progressFilter === "important" && !entryIsImportant)
      || (state.progressFilter === "hidden" && !entryIsHidden);
    if (hiddenByProgress) {
      state.progressFilter = "all";
      filtersChanged = true;
    }
    if (elements.search.value) {
      elements.search.value = "";
      filtersChanged = true;
    }
    if (filtersChanged) {
      savePreferences();
      renderFilters();
      renderMarkers();
    }

    const request = ++focusRequest;
    const target = L.latLng(entry.item.lat, entry.item.lng);
    const currentZoom = map.getZoom();
    const targetPoint = map.latLngToContainerPoint(target);
    const mapSize = map.getSize();
    const proximityTolerance = 100;
    const isNearby =
      targetPoint.x >= -proximityTolerance &&
      targetPoint.y >= -proximityTolerance &&
      targetPoint.x <= mapSize.x + proximityTolerance &&
      targetPoint.y <= mapSize.y + proximityTolerance;
    if (detailPopup && map.hasLayer(detailPopup)) map.closePopup(detailPopup);
    const showTarget = () => {
      if (request === focusRequest) openDetails(entry.item.id);
    };
    if (isNearby) {
      if (request === focusRequest) openDetails(entry.item.id, { autoPan: false });
    } else {
      map.once("moveend", showTarget);
      map.flyTo(target, currentZoom, { duration: 0.55 });
    }
  }

  function openDetails(id, { autoPan = true } = {}) {
    const item = getItem(id);
    if (!item) return;
    selectedId = id;
    const type = typeBySlug.get(item.type);
    const detailElement = selector => elements.details.querySelector(selector);
    detailElement("#detailIcon").innerHTML = sidebarIcon(type);
    detailElement("#detailCategory").textContent = type.name;
    detailElement("#detailName").textContent = item.name;
    detailElement("#detailCoordinates").textContent = `${item.lat.toFixed(7)}, ${item.lng.toFixed(7)}`;
    detailElement("#detailRegion").textContent = item.regionId ?? "—";
    detailElement("#detailPinId").textContent = item.id;
    const detail = item.custom ? null : locationDetails[String(item.slug)];
    const description = item.custom ? item.notes : detail?.description;
    const descriptionElement = detailElement("#detailDescription");
    descriptionElement.innerHTML = renderMarkdown(description || "", {
      hideHiddenJobActivityLines: type?.name === "Fixer"
    });
    descriptionElement.hidden = !description?.trim();
    renderRelatedSummary(description || "");
    const isImportant = important.has(progressKey(item));
    const isCompletable = isJobActivityItem(item);
    const isCompleted = isCompletable && completed.has(progressKey(item));
    const isHidden = !item.custom && hidden.has(progressKey(item));
    detailElement("#importantButton").textContent = isImportant ? "Important" : "Mark as important";
    detailElement("#importantButton").classList.toggle("is-important", isImportant);
    detailElement("#completeButton").hidden = !isCompletable;
    detailElement("#completeButton").textContent = isCompleted ? "Mark as incomplete" : "Mark as complete";
    detailElement("#completeButton").classList.toggle("is-completed", isCompleted);
    detailElement("#completeButton").setAttribute("aria-pressed", String(isCompleted));
    detailElement("#hiddenButton").hidden = item.custom || !adminMode;
    detailElement("#hiddenButton").textContent = isHidden ? "Unhide" : "Hide";
    detailElement("#hiddenButton").setAttribute("aria-pressed", String(isHidden));
    detailElement("#editMarkerButton").hidden = false;
    const lockButton = detailElement("#lockLocationButton");
    lockButton.hidden = !adminMode;
    lockButton.textContent = item.locked ? "Unlock" : "Lock";
    const deleteButton = detailElement("#deleteLocationButton");
    deleteButton.hidden = Boolean(item.locked && !adminMode);
    elements.details.hidden = false;
    elements.details.scrollTop = 0;
    const markerHeight = type?.icon?.height || 44;
    detailPopup.options.autoPan = autoPan;
    detailPopup.options.offset = L.point(0, -(markerHeight + 3));
    detailPopup
      .setLatLng([item.lat, item.lng])
      .setContent(elements.details)
      .openOn(map);
  }

  function closeDetails() {
    if (detailPopup && map.hasLayer(detailPopup)) map.closePopup(detailPopup);
    selectedId = null;
    elements.details.hidden = true;
  }

  async function toggleImportant() {
    if (!selectedId) return;
    const item = getItem(selectedId);
    const key = progressKey(item);
    const wasImportant = important.has(key);
    const button = elements.details.querySelector("#importantButton");
    button.disabled = true;
    try {
      const saved = await apiFetch(`/api/v1/user/locations/${encodeURIComponent(key)}`, {
        method: wasImportant ? "DELETE" : "PUT",
        body: JSON.stringify({ mapId: MAP_ID, defaultHidden: item.defaultHidden === true })
      });
      if (typeof saved.hiddenOverride === "boolean") {
        hiddenOverrides.set(key, saved.hiddenOverride);
        if (saved.hiddenOverride) hidden.add(key);
        else hidden.delete(key);
      }
      if (wasImportant) important.delete(key); else important.add(key);
      renderMarkers(); openDetails(selectedId);
      showToast(wasImportant ? "Importance mark removed" : "Location marked as important");
    } catch (error) {
      showToast(error.message);
    } finally {
      button.disabled = false;
    }
  }

  async function toggleCompleted() {
    if (!selectedId) return;
    const item = getItem(selectedId);
    if (!isJobActivityItem(item)) return;
    const key = progressKey(item);
    const wasCompleted = completed.has(key);
    const button = elements.details.querySelector("#completeButton");
    button.disabled = true;
    try {
      const saved = await apiFetch(`/api/v1/user/locations/${encodeURIComponent(key)}/completed`, {
        method: "PUT",
        body: JSON.stringify({
          mapId: MAP_ID,
          completed: !wasCompleted,
          defaultHidden: item.defaultHidden === true
        })
      });
      if (saved.completed !== !wasCompleted) throw new Error("Completion state was not saved");
      if (saved.completed) completed.add(key); else completed.delete(key);
      renderMarkers();
      openDetails(selectedId);
      showToast(saved.completed ? "Marked as complete" : "Marked as incomplete");
    } catch (error) {
      showToast(error.message);
    } finally {
      button.disabled = false;
    }
  }

  async function toggleHidden() {
    if (!selectedId) return;
    if (!adminMode) return;
    const item = getItem(selectedId);
    if (!item || item.custom) return;
    const key = progressKey(item);
    const wasHidden = hidden.has(key);
    const button = elements.details.querySelector("#hiddenButton");
    button.disabled = true;
    try {
      await apiFetch(`/api/v1/user/locations/${encodeURIComponent(key)}/hidden`, {
        method: "PUT",
        body: JSON.stringify({ mapId: MAP_ID, hidden: !wasHidden })
      });
      if (wasHidden) {
        hidden.delete(key);
        hiddenOverrides.set(key, false);
        if (state.progressFilter === "hidden") state.progressFilter = "all";
      } else {
        hidden.add(key);
        hiddenOverrides.set(key, true);
      }
      savePreferences();
      renderMarkers();
      if (state.progressFilter === "hidden") openDetails(item.id);
      else closeDetails();
      showToast(wasHidden ? "Marker restored" : "Marker hidden");
    } catch (error) {
      showToast(error.message);
    } finally {
      button.disabled = false;
    }
  }

  async function toggleRelatedCollected(markerUrl, button) {
    const item = markerForReference(markerReferenceFromUrl(markerUrl));
    if (!item || !canShowMarkerLink(item)) {
      showToast("That marker is not available");
      return;
    }
    const key = progressKey(item);
    const wasCollected = important.has(key);
    button.disabled = true;
    try {
      await apiFetch(`/api/v1/user/locations/${encodeURIComponent(key)}`, {
        method: wasCollected ? "DELETE" : "PUT",
        body: JSON.stringify({ mapId: MAP_ID, defaultHidden: item.defaultHidden === true })
      });
      if (wasCollected) important.delete(key); else important.add(key);
      button.classList.toggle("is-collected", !wasCollected);
      button.setAttribute("aria-pressed", String(!wasCollected));
      button.setAttribute("aria-label", `${wasCollected ? "Mark as collected:" : "Remove collected mark from"} ${item.name}`);
      button.innerHTML = `<span class="location-collected-icon" aria-hidden="true">${wasCollected ? "○" : "✓"}</span><span>${wasCollected ? "Missing" : "Collected"}</span>`;
      renderMarkers();
      const selectedItem = getItem(selectedId);
      if (selectedItem) {
        const selectedDescription = selectedItem.custom ? selectedItem.notes : locationDetails[String(selectedItem.slug)]?.description;
        renderRelatedSummary(selectedDescription || "");
      }
      showToast(wasCollected ? `${item.name}: collected mark removed` : `${item.name}: marked as collected`);
    } catch (error) {
      showToast(error.message);
    } finally {
      button.disabled = false;
    }
  }

  function setLayer(id) {
    const provider = basemapProviders.get(id) || basemapProviders.get("map");
    if (activeBasemap) map.removeLayer(activeBasemap.layer);
    provider.layer.addTo(map);
    activeBasemap = provider;
    state.layer = provider.id;
    document.querySelectorAll("[data-basemap]").forEach(button => {
      const active = button.dataset.basemap === provider.id;
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", String(active));
    });
    savePreferences();
  }

  function createHdSatelliteLayer() {
    const GAME_X = { scale: 28154.59144083235, offset: 19486.5181386743 };
    const GAME_Y = { scale: 28205.525387347716, offset: -18188.119006909335 };
    const TILE_SIZE = 256;
    const MAX_SOURCE_ZOOM = 7;
    const ZOOM_OFFSET = 9.27;

    function sourcePoint(latlng, zoom) {
      const gameX = GAME_X.scale * latlng.lng + GAME_X.offset;
      const gameY = GAME_Y.scale * latlng.lat + GAME_Y.offset;
      const scale = 2 ** zoom;
      return L.point((gameX / 64 + 128) * scale, (-gameY / 64 + 128) * scale);
    }

    const HdSatelliteGrid = L.GridLayer.extend({
      createTile(coords, done) {
        const canvas = L.DomUtil.create("canvas", "leaflet-tile");
        const targetTopLeft = L.point(coords.x * TILE_SIZE, coords.y * TILE_SIZE);
        const targetBottomRight = targetTopLeft.add([TILE_SIZE, TILE_SIZE]);
        const sourceZoom = Math.max(0, Math.min(MAX_SOURCE_ZOOM, Math.round(coords.z - ZOOM_OFFSET)));
        const sourceTopLeft = sourcePoint(map.unproject(targetTopLeft, coords.z), sourceZoom);
        const sourceBottomRight = sourcePoint(map.unproject(targetBottomRight, coords.z), sourceZoom);
        const sourceWidth = sourceBottomRight.x - sourceTopLeft.x;
        const sourceHeight = sourceBottomRight.y - sourceTopLeft.y;
        const renderWidth = Math.max(1, Math.ceil(sourceWidth));
        const renderHeight = Math.max(1, Math.ceil(sourceHeight));
        canvas.width = renderWidth;
        canvas.height = renderHeight;
        canvas.style.width = `${TILE_SIZE}px`;
        canvas.style.height = `${TILE_SIZE}px`;
        const context = canvas.getContext("2d");
        context.imageSmoothingEnabled = true;
        context.imageSmoothingQuality = "high";
        const minTileX = Math.floor(sourceTopLeft.x / TILE_SIZE);
        const maxTileX = Math.floor((sourceBottomRight.x - 0.001) / TILE_SIZE);
        const minTileY = Math.floor(sourceTopLeft.y / TILE_SIZE);
        const maxTileY = Math.floor((sourceBottomRight.y - 0.001) / TILE_SIZE);
        const worldTiles = 2 ** sourceZoom;
        const jobs = [];

        for (let tileY = minTileY; tileY <= maxTileY; tileY += 1) {
          for (let tileX = minTileX; tileX <= maxTileX; tileX += 1) {
            if (tileX < 0 || tileY < 0 || tileX >= worldTiles || tileY >= worldTiles) continue;
            jobs.push(new Promise(resolve => {
              const image = new Image();
              image.decoding = "async";
              image.onload = () => {
                const tileLeft = tileX * TILE_SIZE;
                const tileTop = tileY * TILE_SIZE;
                const sourceLeft = Math.max(sourceTopLeft.x, tileLeft);
                const sourceTop = Math.max(sourceTopLeft.y, tileTop);
                const sourceRight = Math.min(sourceBottomRight.x, tileLeft + TILE_SIZE);
                const sourceBottom = Math.min(sourceBottomRight.y, tileTop + TILE_SIZE);
                const destinationLeft = (sourceLeft - sourceTopLeft.x) / sourceWidth * renderWidth;
                const destinationTop = (sourceTop - sourceTopLeft.y) / sourceHeight * renderHeight;
                const destinationWidth = (sourceRight - sourceLeft) / sourceWidth * renderWidth;
                const destinationHeight = (sourceBottom - sourceTop) / sourceHeight * renderHeight;
                context.drawImage(
                  image,
                  sourceLeft - tileLeft,
                  sourceTop - tileTop,
                  sourceRight - sourceLeft,
                  sourceBottom - sourceTop,
                  destinationLeft,
                  destinationTop,
                  destinationWidth + 0.25,
                  destinationHeight + 0.25
                );
                resolve();
              };
              image.onerror = resolve;
              image.src = `/hd-tiles/${sourceZoom}/${tileX}/${tileY}.webp`;
            }));
          }
        }

        Promise.all(jobs).then(() => done(null, canvas));
        return canvas;
      }
    });

    return new HdSatelliteGrid({
      minZoom: data.map.minZoom,
      maxZoom: data.map.maxZoom,
      tileSize: TILE_SIZE,
      noWrap: true,
      keepBuffer: 3,
      updateWhenZooming: false,
      updateWhenIdle: true,
      attribution: "HD map tiles © Piggyback / CD PROJEKT RED"
    });
  }

  function createBasemapProviders() {
    const sharedOptions = {
      minZoom: data.map.minZoom,
      maxZoom: data.map.maxZoom,
      maxNativeZoom: data.map.maxNativeZoom,
      noWrap: true,
      keepBuffer: 4,
      updateWhenZooming: false,
      updateWhenIdle: true
    };
    return new Map([
      ["map", { id: "map", layer: L.tileLayer(data.map.tilesets[0], { ...sharedOptions, attribution: "Map tiles © MapGenie" }) }],
      ["satellite", { id: "satellite", layer: L.tileLayer(data.map.tilesets[1], { ...sharedOptions, attribution: "Satellite tiles © MapGenie" }) }],
      ["hdSatellite", { id: "hdSatellite", layer: createHdSatelliteLayer() }]
    ]);
  }

  function openMarkerDialog(item = null, latlng = null) {
    const isDefault = Boolean(item && !item.custom);
    $("#markerDialogTitle").textContent = isDefault ? "Edit default marker" : item ? "Edit custom marker" : "Add custom marker";
    $("#markerDialogContext").textContent = isDefault ? "DEFAULT LOCATION" : "CUSTOM LOCATION";
    $("#customId").value = item?.custom ? item.id : "";
    $("#defaultSlug").value = isDefault ? String(item.slug) : "";
    $("#customName").value = item?.name || "";
    $("#customName").readOnly = isDefault && !adminMode;
    const defaultType = data.types.find(type => !type.isParent)?.slug;
    $("#customType").value = item?.type && typeBySlug.has(item.type) ? item.type : defaultType;
    $("#customType").disabled = isDefault && !adminMode;
    const latitude = item?.lat ?? latlng?.lat ?? data.map.initialLat;
    const longitude = item?.lng ?? latlng?.lng ?? data.map.initialLng;
    $("#customLat").value = isDefault ? String(latitude) : latitude.toFixed(7);
    $("#customLng").value = isDefault ? String(longitude) : longitude.toFixed(7);
    $("#customLat").readOnly = isDefault;
    $("#customLng").readOnly = isDefault;
    $("#markerNotesLabel").textContent = "Notes";
    $("#customNotes").maxLength = isDefault ? 10000 : 500;
    $("#customNotes").readOnly = false;
    $("#customNotes").value = isDefault
      ? locationDetails[String(item.slug)]?.description || ""
      : item?.notes || "";
    $("#markerSaveButton").hidden = false;
    $("#markerSaveButton").textContent = isDefault ? "Save changes" : "Save marker";
    $("#markerDialog").showModal();
    setTimeout(() => $("#customName").focus(), 0);
  }

  async function saveMarker(event) {
    event.preventDefault();
    const id = $("#customId").value;
    const locationId = $("#defaultSlug").value;
    const submit = event.currentTarget.querySelector("button[type=submit]");
    submit.disabled = true;
    try {
      if (locationId) {
        const targetId = selectedId;
        const currentMarker = entryBySlug.get(locationId)?.item;
        if (!currentMarker) throw new Error("Default marker could not be found");
        const saved = await apiFetch(`/api/v1/user/marker-overrides/${encodeURIComponent(locationId)}`, {
          method: "PUT",
          body: JSON.stringify({
            mapId: MAP_ID,
            name: adminMode ? $("#customName").value.trim() : currentMarker.name,
            type: adminMode ? $("#customType").value : currentMarker.type,
            description: $("#customNotes").value
          })
        });
        markerOverrides.set(locationId, saved);
        applyMarkerOverrides();
        activeTypes.add(saved.type);
        savePreferences();
        $("#markerDialog").close();
        refreshEntries(); renderFilters(); renderMarkers(); openDetails(targetId);
        showToast("Marker override saved");
        return;
      }

      const item = {
        ...(id ? { id } : {}), mapId: MAP_ID,
        name: $("#customName").value.trim(), type: $("#customType").value,
        lat: Number($("#customLat").value), lng: Number($("#customLng").value), notes: $("#customNotes").value.trim(),
        regionId: null, custom: true
      };
      const saved = await apiFetch(id ? `/api/v1/user/custom-markers/${encodeURIComponent(id)}` : "/api/v1/user/custom-markers", {
        method: id ? "PUT" : "POST",
        body: JSON.stringify(item)
      });
      state.custom = id ? state.custom.map(entry => entry.id === id ? saved : entry) : [...state.custom, saved];
      activeTypes.add(saved.type);
      savePreferences(); $("#markerDialog").close(); refreshEntries(); renderFilters(); renderMarkers(); openDetails(saved.id);
      showToast(id ? "Custom marker updated" : "Custom marker added");
    } catch (error) {
      showToast(error.message);
    } finally {
      submit.disabled = false;
    }
  }

  function beginAddMode() {
    addMode = true;
    closeDetails();
    elements.addHint.hidden = false;
    map.getContainer().style.cursor = "crosshair";
    map.once("click", event => {
      if (!addMode) return;
      endAddMode();
      openMarkerDialog(null, event.latlng);
    });
  }

  function endAddMode() {
    addMode = false;
    elements.addHint.hidden = true;
    map.getContainer().style.cursor = "";
  }

  async function toggleLocationLock() {
    const item = getItem(selectedId);
    if (!adminMode || !item) return;
    try {
      const saved = await apiFetch(`/api/v1/locations/${encodeURIComponent(progressKey(item))}/lock`, {
        method: "PUT",
        body: JSON.stringify({ mapId: MAP_ID, locked: !item.locked, adminPassword })
      });
      item.locked = saved.locked;
      openDetails(selectedId, { autoPan: false });
      showToast(saved.locked ? "Pin locked" : "Pin unlocked");
    } catch (error) {
      showToast(error.message);
    }
  }

  async function deleteLocation() {
    const item = getItem(selectedId);
    if (!item || (item.locked && !adminMode) || !confirm(`Delete “${item.name}”?`)) return;
    try {
      const endpoint = item.custom
        ? `/api/v1/user/custom-markers/${encodeURIComponent(item.id)}?mapId=${MAP_ID}`
        : `/api/v1/locations/${encodeURIComponent(progressKey(item))}?mapId=${MAP_ID}`;
      await apiFetch(endpoint, {
        method: "DELETE",
        body: JSON.stringify({ mapId: MAP_ID, ...(adminMode ? { adminPassword } : {}) })
      });
      const key = progressKey(item);
      if (item.custom) {
        state.custom = state.custom.filter(entry => entry.id !== item.id);
      } else {
        baseMarkers.delete(String(item.slug));
        delete baseLocationDetails[String(item.slug)];
        delete locationDetails[String(item.slug)];
        markerOverrides.delete(String(item.slug));
        applyMarkerOverrides();
      }
      important.delete(key);
      completed.delete(key);
      hidden.delete(key);
      hiddenOverrides.delete(key);
      closeDetails();
      refreshEntries();
      renderFilters();
      renderMarkers();
      showToast("Pin deleted");
    } catch (error) { showToast(error.message); }
  }

  function exportData() {
    if (!adminMode) {
      showToast("Enable admin mode to export data");
      return;
    }
    const payload = {
      version: 7,
      exportedAt: new Date().toISOString(),
      important: [...important],
      completed: [...completed],
      hidden: [...hidden],
      hiddenOverrides: Object.fromEntries(hiddenOverrides),
      custom: state.custom,
      markerOverrides: [...markerOverrides.values()]
    };
    const url = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = url; link.download = `night-city-progress-${new Date().toISOString().slice(0,10)}.json`; link.click();
    URL.revokeObjectURL(url); showToast("Progress exported");
  }

  async function importData(file) {
    if (!adminMode) {
      showToast("Enable admin mode to import data");
      return;
    }
    try {
      const payload = JSON.parse(await file.text());
      const importantLocations = payload.important ?? payload.found;
      if (!Array.isArray(importantLocations) || !Array.isArray(payload.custom)) throw new Error("Invalid backup format");
      if (payload.completed !== undefined && !Array.isArray(payload.completed)) throw new Error("Invalid completed markers in backup");
      if (payload.hidden !== undefined && !Array.isArray(payload.hidden)) throw new Error("Invalid hidden markers in backup");
      if (payload.hiddenOverrides !== undefined && (
        !payload.hiddenOverrides
        || typeof payload.hiddenOverrides !== "object"
        || Array.isArray(payload.hiddenOverrides)
        || Object.values(payload.hiddenOverrides).some(value => typeof value !== "boolean")
      )) throw new Error("Invalid hidden marker overrides in backup");
      if (payload.markerOverrides !== undefined && !Array.isArray(payload.markerOverrides)) throw new Error("Invalid marker overrides in backup");
      const result = await apiFetch("/api/v1/user/import", {
        method: "POST",
        body: JSON.stringify({
          mapId: MAP_ID,
          important: importantLocations,
          completed: payload.completed ?? [],
          ...(payload.hidden !== undefined ? { hidden: payload.hidden } : {}),
          ...(payload.hiddenOverrides !== undefined ? { hiddenOverrides: payload.hiddenOverrides } : {}),
          defaultHidden: defaultHiddenMap(payload.custom),
          custom: payload.custom,
          ...(payload.markerOverrides !== undefined ? { markerOverrides: payload.markerOverrides } : {})
        })
      });
      const [mapState, customState, overrideState] = await Promise.all([
        apiFetch(`/api/v1/user/map-data/${MAP_ID}`),
        apiFetch(`/api/v1/user/custom-markers?mapId=${MAP_ID}`),
        apiFetch(`/api/v1/user/marker-overrides?mapId=${MAP_ID}`)
      ]);
      applyMapState(mapState);
      state.custom = normalizeCustomMarkers(customState.markers || []);
      markerOverrides = new Map((overrideState.overrides || []).map(override => [String(override.locationId), override]));
      applyMarkerOverrides();
      refreshEntries(); renderFilters(); renderMarkers(); closeDetails(); showToast(`${result.important} importance marks imported`);
    } catch (error) { showToast(error.message); }
  }

  function configureAdaptiveWheelZoom() {
    let precisionGestureUntil = 0;
    map.getContainer().addEventListener("wheel", event => {
      const now = performance.now();
      const delta = Math.abs(event.deltaY);
      const looksLikePrecisionInput = event.deltaMode === WheelEvent.DOM_DELTA_PIXEL
        && (delta < 50 || !Number.isInteger(event.deltaY));
      if (looksLikePrecisionInput) precisionGestureUntil = now + 180;
      map.options.wheelPxPerZoomLevel = now < precisionGestureUntil ? 40 : 90;
    }, { capture: true, passive: true });
  }

  function bindEvents() {
    configureAdaptiveWheelZoom();
    map.on("zoomend", renderRegions);
    map.on("moveend", renderViewportMarkers);
    elements.search.addEventListener("input", renderMarkers);
    document.addEventListener("keydown", event => {
      if (event.key === "/" && !["INPUT","TEXTAREA","SELECT"].includes(document.activeElement.tagName)) { event.preventDefault(); elements.search.focus(); }
      if (event.key === "Escape" && addMode) endAddMode();
    });
    $("#showAllButton").addEventListener("click", () => { activeTypes = new Set([...typeBySlug.values()].filter(type => !type.isParent).map(type => type.slug)); savePreferences(); renderFilters(); renderMarkers(); });
    $("#hideAllButton").addEventListener("click", () => { activeTypes.clear(); savePreferences(); renderFilters(); renderMarkers(); });
    elements.progressFilters.forEach(button => button.addEventListener("click", () => {
      if (button.dataset.progressFilter === "hidden" && !adminMode) return;
      state.progressFilter = button.dataset.progressFilter;
      savePreferences();
      renderMarkers();
    }));
    $("#adminButton").addEventListener("click", openAdminDialog);
    $("#adminForm").addEventListener("submit", async event => {
      event.preventDefault();
      const updatingPassword = adminMode;
      const submit = $(updatingPassword ? "#adminPasswordChangeButton" : "#adminSubmitButton");
      submit.disabled = true;
      try {
        if (updatingPassword) {
          const newPassword = $("#adminNewPassword").value;
          await apiFetch("/api/v1/admin/password", {
            method: "POST",
            body: JSON.stringify({
              currentPassword: $("#adminCurrentPassword").value,
              newPassword
            })
          });
          adminPassword = newPassword;
          $("#adminCurrentPassword").value = "";
          $("#adminNewPassword").value = "";
          $("#adminDialog").close();
          showToast("Admin password updated");
        } else {
          const password = $("#adminPassword").value;
          await apiFetch("/api/v1/admin/login", {
            method: "POST",
            body: JSON.stringify({ password })
          });
          adminPassword = password;
          setAdminMode(true);
          $("#adminDialog").close();
          showToast("Admin mode enabled");
        }
      } catch (error) {
        $("#adminError").textContent = error.message;
        $("#adminError").hidden = false;
      } finally {
        submit.disabled = false;
      }
    });
    $("#disableAdminButton").addEventListener("click", () => {
      setAdminMode(false);
      $("#adminDialog").close();
      showToast("Admin mode disabled");
    });
    document.querySelectorAll("[data-basemap]").forEach(button => {
      button.addEventListener("click", () => setLayer(button.dataset.basemap));
    });
    $("#closeDetails").addEventListener("click", () => { focusRequest += 1; closeDetails(); });
    $("#detailDescription").addEventListener("click", event => {
      const collectedToggle = event.target.closest("[data-collected-marker-url]");
      if (collectedToggle) {
        event.preventDefault();
        event.stopPropagation();
        toggleRelatedCollected(collectedToggle.dataset.collectedMarkerUrl, collectedToggle);
        return;
      }
      const link = event.target.closest("[data-marker-url]");
      if (!link) return;
      event.preventDefault();
      event.stopPropagation();
      focusLocation(link.dataset.markerUrl);
    });
    $("#importantButton").addEventListener("click", toggleImportant);
    $("#completeButton").addEventListener("click", toggleCompleted);
    $("#hiddenButton").addEventListener("click", toggleHidden);
    $("#addMarkerButton").addEventListener("click", beginAddMode);
    $("#editMarkerButton").addEventListener("click", () => openMarkerDialog(getItem(selectedId)));
    $("#lockLocationButton").addEventListener("click", toggleLocationLock);
    $("#deleteLocationButton").addEventListener("click", deleteLocation);
    $("#markerForm").addEventListener("submit", saveMarker);
    $("#dataButton").addEventListener("click", () => {
      if (adminMode) $("#dataDialog").showModal();
    });
    $("#exportButton").addEventListener("click", exportData);
    $("#importInput").addEventListener("change", event => { if (event.target.files[0]) importData(event.target.files[0]); event.target.value = ""; });
    $("#resetDefaultsButton").addEventListener("click", async () => {
      if (!adminMode) {
        showToast("Enable admin mode to reset data");
        return;
      }
      if (!confirm("Reset all map data to current upstream defaults? This clears importance and completion marks, visibility changes, custom markers, and marker edits. Your admin password will be kept.")) return;
      const button = $("#resetDefaultsButton");
      button.disabled = true;
      try {
        await apiFetch("/api/v1/admin/reset", { method: "POST", body: JSON.stringify({}) });
        localStorage.removeItem(LEGACY_STORAGE_KEY);
        window.location.reload();
      } catch (error) {
        showToast(error.message);
      } finally {
        button.disabled = false;
      }
    });
    document.querySelectorAll("[data-close]").forEach(button => button.addEventListener("click", () => document.getElementById(button.dataset.close).close()));
    $("#menuButton").addEventListener("click", () => elements.sidebar.classList.add("open"));
    $("#closeSidebar").addEventListener("click", () => elements.sidebar.classList.remove("open"));
    $("#mobileSearchButton").addEventListener("click", () => { elements.sidebar.classList.add("open"); setTimeout(() => elements.search.focus(), 180); });
  }

  async function initialize() {
    try {
      const [mapFile, locationsState, mapState, customState, overrideState] = await Promise.all([
        fetch("assets/data/map-data.json?v=16").then(response => { if (!response.ok) throw new Error(`HTTP ${response.status}`); return response.json(); }),
        apiFetch(`/api/v1/locations?mapId=${MAP_ID}`),
        apiFetch(`/api/v1/user/map-data/${MAP_ID}`),
        apiFetch(`/api/v1/user/custom-markers?mapId=${MAP_ID}`),
        apiFetch(`/api/v1/user/marker-overrides?mapId=${MAP_ID}`)
      ]);
      data = mapFile;
      data.markers = (locationsState.locations || []).filter(location => !location.custom);
      applyMarkerSpriteMetadata();
      locationDetails = Object.fromEntries(data.markers.map(marker => [String(marker.slug), marker]));
      baseMarkers = new Map(data.markers.map(marker => [String(marker.slug), marker]));
      baseLocationDetails = locationDetails;
      applyMapState(mapState);
      state.custom = customState.markers || [];

      const legacyImportant = legacyState.important || legacyState.found || [];
      if (important.size === 0 && state.custom.length === 0 && (legacyImportant.length || legacyState.custom?.length)) {
        const markerIds = new Map(data.markers.map(marker => [String(marker.id), String(marker.slug)]));
        const migratedImportant = legacyImportant.map(value => markerIds.get(String(value)) || String(value));
        await apiFetch("/api/v1/user/import", {
          method: "POST",
          body: JSON.stringify({
            mapId: MAP_ID,
            important: migratedImportant,
            defaultHidden: defaultHiddenMap(legacyState.custom || []),
            custom: legacyState.custom || []
          })
        });
        const [migratedMapState, migratedCustom] = await Promise.all([
          apiFetch(`/api/v1/user/map-data/${MAP_ID}`),
          apiFetch(`/api/v1/user/custom-markers?mapId=${MAP_ID}`)
        ]);
        applyMapState(migratedMapState);
        state.custom = migratedCustom.markers || [];
        localStorage.removeItem(LEGACY_STORAGE_KEY);
        showToast("Browser progress migrated to SQLite");
      }
      typeBySlug = new Map(data.types.map(type => [type.slug, type]));
      markerOverrides = new Map((overrideState.overrides || []).map(override => [String(override.locationId), override]));
      applyMarkerOverrides();
      state.custom = normalizeCustomMarkers(state.custom);
      const leafTypes = data.types.filter(type => !type.isParent);
      activeTypes = new Set(leafTypes.filter(type => !state.hiddenTypes.includes(type.slug)).map(type => type.slug));

      map = L.map("map", {
        minZoom: data.map.minZoom,
        maxZoom: data.map.maxZoom,
        zoomControl: true,
        preferCanvas: true,
        zoomSnap: 0.125,
        zoomDelta: 1,
        wheelPxPerZoomLevel: 90,
        wheelDebounceTime: 16
      })
        .setView([data.map.initialLat, data.map.initialLng], Math.min(data.map.maxZoom, data.map.initialZoom + 2));
      map.setMaxBounds([[0.25, -1.12], [1.08, -0.28]]);
      detailPopup = L.popup({
        className: "location-popup",
        closeButton: false,
        closeOnClick: true,
        autoPan: true,
        keepInView: false,
        minWidth: 280,
        maxWidth: 460,
        autoPanPadding: [24, 24]
      });
      map.on("popupclose", event => {
        if (event.popup !== detailPopup) return;
        selectedId = null;
        elements.details.hidden = true;
      });
      map.createPane("regionBorders");
      map.getPane("regionBorders").style.zIndex = "350";
      map.getPane("regionBorders").style.pointerEvents = "none";
      map.createPane("regionLabels");
      map.getPane("regionLabels").style.zIndex = "360";
      map.getPane("regionLabels").style.pointerEvents = "none";
      basemapProviders = createBasemapProviders();
      regionLayer = L.layerGroup().addTo(map);
      displayLayer = L.layerGroup().addTo(map);
      setLayer(state.layer);
      refreshEntries();

      $("#customType").innerHTML = leafTypes.map(type => `<option value="${type.slug}">${escapeHtml(type.name)}</option>`).join("");
      renderFilters(); renderRegions(); renderMarkers(); bindEvents();
    } catch (error) {
      elements.filters.innerHTML = `<div class="loading">Map data could not be loaded: ${escapeHtml(error.message)}</div>`;
      console.error(error);
    }
  }

  initialize();
})();
