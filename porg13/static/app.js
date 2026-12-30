const photoGrid = document.querySelector("#photo-grid");
const videoGrid = document.querySelector("#video-grid");
const searchInput = document.querySelector("#search");
const dateFromInput = document.querySelector("#date-from");
const dateToInput = document.querySelector("#date-to");
const cameraFilterInput = document.querySelector("#camera-filter");
const toast = document.querySelector("#toast");
const scanButton = document.querySelector("#scan-button");
const scanOverview = document.querySelector("#scan-overview");
const scanMini = document.querySelector("#scan-mini");
const scanMiniProgress = document.querySelector("#scan-mini-progress");
const scanMiniPercent = document.querySelector("#scan-mini-percent");
const selectionToolbar = document.querySelector("#selection-toolbar");
const selectionCount = document.querySelector("#selection-count");
const albumTarget = document.querySelector("#album-target");
const addToAlbumButton = document.querySelector("#add-to-album");
const albumGroups = document.querySelector("#album-groups");
const albumBrowser = document.querySelector("#album-browser");
const albumDetail = document.querySelector("#album-detail");
const albumPhotoGrid = document.querySelector("#album-photo-grid");
const createAlbumDialog = document.querySelector("#create-album-dialog");
const createAlbumForm = document.querySelector("#create-album-form");
const albumNameInput = document.querySelector("#album-name");
const albumCategoryInput = document.querySelector("#album-category");
const scanIntervalInput = document.querySelector("#scan-interval");
const sizeInput = document.querySelector("#thumbnail-size");
const sizeOutput = document.querySelector("#size-value");
const savedThumbnailScale = localStorage.getItem("pictureorg-thumbnail-scale");
const previousThumbnailSizeValue = localStorage.getItem("pictureorg-thumbnail-size");
const previousThumbnailSize = Number(previousThumbnailSizeValue);
const initialThumbnailScale = savedThumbnailScale !== null
  ? Number(savedThumbnailScale)
  : previousThumbnailSizeValue !== null && Number.isFinite(previousThumbnailSize)
    ? Math.round((previousThumbnailSize - 120) / 3)
    : Number(sizeInput.value);
let thumbnailScale = Number.isFinite(initialThumbnailScale)
  ? Math.min(100, Math.max(0, initialThumbnailScale))
  : Number(sizeInput.value);
let currentMediaType = "photo";
let latestScanStatus = null;
let folderStates = [];
let scanInterval = "off";
const folderRows = new Map();
const selectedPhotoIds = new Set();
let manualAlbums = [];
let currentAlbum = null;
let createAlbumWithSelection = false;
let photos = [];
let viewerIndex = 0;
let viewerZoom = 1;
let photoMap = null;
let mapMarkers = [];

function getScanPercentage(checked, total, completed = false) {
  if (total == null) return null;
  if (total === 0) return completed ? 100 : 0;
  return Math.min(100, Math.floor((checked || 0) * 100 / total));
}

function locationProgressLabel(location) {
  if (location.total == null) {
    return `${location.discovered || 0} media files found so far`;
  }
  const percentage = getScanPercentage(location.checked, location.total);
  return `${location.checked || 0} of ${location.total} files checked · ${percentage}%`;
}

function setThumbnailScale(scale) {
  thumbnailScale = Math.min(100, Math.max(0, scale));
  const columnWidth = Math.round(120 + thumbnailScale * 3);
  sizeInput.value = String(thumbnailScale);
  sizeOutput.value = `${thumbnailScale}%`;
  document.documentElement.style.setProperty("--thumbnail-size", `${columnWidth}px`);
  localStorage.setItem("pictureorg-thumbnail-scale", String(thumbnailScale));
}

function setSidebarCollapsed(collapsed) {
  document.body.classList.toggle("sidebar-collapsed", collapsed);
  const button = document.querySelector("#toggle-sidebar");
  const label = collapsed ? "Expand navigation" : "Collapse navigation";
  button.setAttribute("aria-label", label);
  button.title = label;
  button.setAttribute("aria-expanded", String(!collapsed));
  localStorage.setItem("pictureorg-sidebar-collapsed", String(collapsed));
}

function showToast(message) {
  toast.textContent = message;
  toast.classList.remove("hidden");
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(() => toast.classList.add("hidden"), 3500);
}

async function api(url, options) {
  const response = await fetch(url, {
    ...options,
    headers: { Accept: "application/json", ...(options?.headers || {}) },
  });
  const text = await response.text();
  let data;
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    const detail = text.replace(/<[^>]*>/g, " ").replace(/\\s+/g, " ").trim().slice(0, 240);
    throw new Error(
      `Server returned a non-JSON response (${response.status}). ` +
      (detail || "Check that the current PictureOrg server is running.")
    );
  }
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}

async function refreshStats() {
  const stats = await api("/api/stats");
  document.querySelector("#photo-stats").textContent = `${stats.photos} photos`;
  document.querySelector("#video-stats").textContent = `${stats.videos} videos`;
}

function updateSelectionToolbar() {
  const count = selectedPhotoIds.size;
  selectionToolbar.classList.toggle("hidden", count === 0);
  selectionCount.textContent = `${count} selected`;
  albumTarget.replaceChildren();

  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = manualAlbums.length ? "Choose an album" : "Create an album first";
  albumTarget.append(placeholder);
  for (const album of manualAlbums) {
    const option = document.createElement("option");
    option.value = String(album.id);
    option.textContent = album.name;
    albumTarget.append(option);
  }
  addToAlbumButton.disabled = manualAlbums.length === 0;
}

function setPhotoSelected(photoId, selected, checkbox) {
  if (selected && !selectedPhotoIds.has(photoId) && selectedPhotoIds.size >= 500) {
    checkbox.checked = false;
    showToast("Select up to 500 items at a time");
    return;
  }
  if (selected) selectedPhotoIds.add(photoId);
  else selectedPhotoIds.delete(photoId);
  updateSelectionToolbar();
}

function renderMediaCards(items, grid, album = null) {
  grid.replaceChildren();
  for (const photo of items) {
    const card = document.createElement("div");
    card.className = "photo-card";

    const openButton = document.createElement("button");
    openButton.type = "button";
    openButton.className = "photo-open";
    openButton.title = photo.filename;
    const image = document.createElement("img");
    image.loading = "lazy";
    image.src = `/api/photos/${photo.id}/thumbnail`;
    image.alt = photo.filename;
    openButton.append(image);
    if (photo.media_type === "video") {
      card.classList.add("video-card");
      const badge = document.createElement("span");
      badge.className = "video-badge";
      badge.textContent = "VIDEO";
      openButton.append(badge);
    }
    openButton.addEventListener("click", () => openPhoto(photo));
    card.append(openButton);

    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.className = "photo-select";
    checkbox.checked = selectedPhotoIds.has(photo.id);
    checkbox.setAttribute("aria-label", `Select ${photo.filename}`);
    checkbox.addEventListener("change", () =>
      setPhotoSelected(photo.id, checkbox.checked, checkbox)
    );
    card.append(checkbox);

    if (album?.kind === "manual") {
      const removeButton = document.createElement("button");
      removeButton.type = "button";
      removeButton.className = "remove-album-photo";
      removeButton.textContent = "Remove";
      removeButton.title = "Remove from this album (keeps the original file)";
      removeButton.addEventListener("click", () => removeAlbumPhoto(photo.id));
      card.append(removeButton);
    }
    grid.append(card);
  }
}

function renderPhotoTimeline(items, grid) {
  grid.replaceChildren();
  const groups = new Map();
  for (const photo of items) {
    const date = photo.taken_at ? new Date(photo.taken_at) : null;
    const key = date && !Number.isNaN(date.valueOf())
      ? `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`
      : "undated";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(photo);
  }
  for (const [key, group] of groups) {
    const section = document.createElement("section");
    section.className = "timeline-month";
    const heading = document.createElement("h2");
    if (key === "undated") heading.textContent = "Date unknown";
    else {
      const [year, month] = key.split("-").map(Number);
      heading.textContent = new Date(year, month - 1, 1).toLocaleDateString(undefined, { month: "long", year: "numeric" });
    }
    const count = document.createElement("span");
    count.textContent = `${group.length} ${group.length === 1 ? "photo" : "photos"}`;
    heading.append(count);
    const cards = document.createElement("div");
    cards.className = "photo-grid timeline-month-grid";
    renderMediaCards(group, cards);
    section.append(heading, cards);
    grid.append(section);
  }
}

async function loadPhotos(mediaType = currentMediaType) {
  currentMediaType = mediaType;
  const grid = mediaType === "video" ? videoGrid : photoGrid;
  const emptyState = document.querySelector(
    mediaType === "video" ? "#video-empty-state" : "#photo-empty-state"
  );
  const query = new URLSearchParams({
    limit: "500", q: searchInput.value, type: mediaType,
    date_from: dateFromInput.value, date_to: dateToInput.value,
    camera: cameraFilterInput.value.trim(),
  });
  const data = await api(`/api/photos?${query}`);
  photos = data.photos;
  if (mediaType === "photo") renderPhotoTimeline(photos, grid);
  else renderMediaCards(photos, grid);
  emptyState.classList.toggle("hidden", photos.length > 0);
  updateSelectionToolbar();
  await refreshStats();
}

let duplicatePollTimer = null;
let similarPollTimer = null;

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const index = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
  return `${(bytes / (1024 ** index)).toFixed(index ? 1 : 0)} ${units[index]}`;
}

async function loadDuplicates() {
  try {
    const [status, data] = await Promise.all([api("/api/duplicates/status"), api("/api/duplicates")]);
    const progress = document.querySelector("#duplicate-progress");
    const groupsNode = document.querySelector("#duplicate-groups");
    const summary = document.querySelector("#duplicate-summary");
    const empty = document.querySelector("#duplicate-empty");
    const scanButton = document.querySelector("#duplicate-scan-button");
    progress.classList.toggle("hidden", status.status !== "running");
    scanButton.disabled = status.status === "running";
    if (status.status === "running") {
      document.querySelector("#duplicate-status-text").textContent = "Checking files for exact matches…";
      document.querySelector("#duplicate-progress-count").textContent = `${status.checked} / ${status.total}`;
      const bar = document.querySelector("#duplicate-progress-bar");
      bar.max = Math.max(1, status.total); bar.value = status.checked;
      if (duplicatePollTimer) clearTimeout(duplicatePollTimer);
      duplicatePollTimer = setTimeout(loadDuplicates, 1000);
    } else if (status.status === "error") {
      showToast(`Duplicate scan failed: ${status.error}`);
    }
    const copies = data.groups.reduce((sum, group) => sum + group.copies, 0);
    const reclaimable = data.groups.reduce((sum, group) => sum + group.recoverable_size, 0);
    summary.textContent = data.groups.length
      ? `${data.groups.length} duplicate groups · ${copies} files · ${formatBytes(reclaimable)} potentially reclaimable`
      : status.status === "completed" ? "No exact duplicates found" : "Run a scan to check your library";
    groupsNode.replaceChildren();
    for (const [index, group] of data.groups.entries()) {
      const section = document.createElement("section"); section.className = "duplicate-group";
      const heading = document.createElement("div"); heading.className = "duplicate-group-heading";
      const title = document.createElement("h2"); title.textContent = `Duplicate group ${index + 1}`;
      const meta = document.createElement("span"); meta.textContent = `${group.copies} identical files · ${formatBytes(group.recoverable_size)} potentially reclaimable`;
      heading.append(title, meta);
      const grid = document.createElement("div"); grid.className = "photo-grid duplicate-grid";
      renderMediaCards(group.items, grid);
      const paths = document.createElement("div"); paths.className = "duplicate-paths";
      for (const item of group.items) { const line = document.createElement("div"); line.textContent = item.path; paths.append(line); }
      section.append(heading, grid, paths); groupsNode.append(section);
    }
    empty.classList.toggle("hidden", data.groups.length > 0 || status.status === "running");
    if (status.status === "completed") document.querySelector("#duplicate-status-text").textContent = `Scan complete · ${status.checked} files checked`;
  } catch (error) { showToast(error.message); }
}


async function loadSimilarPhotos() {
  try {
    const [status, data] = await Promise.all([api("/api/similar/status"), api("/api/similar")]);
    const progress = document.querySelector("#similar-progress");
    const scanButton = document.querySelector("#similar-scan-button");
    const summary = document.querySelector("#similar-summary");
    const groupsNode = document.querySelector("#similar-groups");
    const empty = document.querySelector("#similar-empty");
    progress.classList.toggle("hidden", status.status !== "running");
    scanButton.disabled = status.status === "running";
    if (status.status === "running") {
      document.querySelector("#similar-status-text").textContent = "Analyzing photo appearance locally…";
      document.querySelector("#similar-progress-count").textContent = `${status.checked} / ${status.total}`;
      const bar = document.querySelector("#similar-progress-bar");
      bar.max = Math.max(1, status.total); bar.value = status.checked;
      if (similarPollTimer) clearTimeout(similarPollTimer);
      similarPollTimer = setTimeout(loadSimilarPhotos, 1200);
    } else if (status.status === "error") {
      showToast(`Similarity scan failed: ${status.error}`);
    }
    summary.textContent = data.groups.length
      ? `${data.groups.length} visually similar groups · ${data.groups.reduce((n, g) => n + g.count, 0)} photos`
      : status.status === "completed" ? "No visually similar groups found" : "Run a scan to analyze your photos";
    groupsNode.replaceChildren();
    for (const [index, group] of data.groups.entries()) {
      const section = document.createElement("section"); section.className = "duplicate-group";
      const heading = document.createElement("div"); heading.className = "duplicate-group-heading";
      const title = document.createElement("h3"); title.textContent = `Similar photo group ${index + 1}`;
      const note = document.createElement("span"); note.textContent = `${group.count} visually similar photos · Review before treating as duplicates`;
      heading.append(title, note);
      const grid = document.createElement("div"); grid.className = "photo-grid duplicate-grid";
      renderMediaCards(group.items, grid);
      const paths = document.createElement("div"); paths.className = "duplicate-paths";
      for (const item of group.items) {
        const line = document.createElement("div");
        line.textContent = `${item.filename} · ${item.width || "?"} × ${item.height || "?"} · ${formatBytes(item.size)} · ${item.path}`;
        paths.append(line);
      }
      section.append(heading, grid, paths); groupsNode.append(section);
    }
    empty.classList.toggle("hidden", data.groups.length > 0 || status.status === "running");
    if (status.status === "completed") document.querySelector("#similar-status-text").textContent = `Analysis complete · ${status.checked} photos checked`;
  } catch (error) { showToast(error.message); }
}

function renderAlbumGroups(catalog) {
  const groups = [
    ["Manual albums", catalog.manual],
    ["By year", catalog.years],
    ["By month", catalog.months],
    ["Source folders", catalog.folders],
    ["GPS areas (approximate)", catalog.locations],
  ];
  albumGroups.replaceChildren();
  let hasAlbums = false;
  for (const [title, albums] of groups) {
    if (!albums.length) continue;
    hasAlbums = true;
    const section = document.createElement("section");
    section.className = "album-group";
    const heading = document.createElement("h2");
    heading.textContent = title;
    const tiles = document.createElement("div");
    tiles.className = "album-tile-list";
    for (const album of albums) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "album-tile";
      const name = document.createElement("span");
      name.className = "album-tile-name";
      name.textContent = album.name;
      const count = document.createElement("span");
      count.className = "album-tile-count";
      count.textContent = `${album.count} ${album.count === 1 ? "item" : "items"}`;
      button.append(name, count);
      button.addEventListener("click", () => openAlbum(album));
      tiles.append(button);
    }
    section.append(heading, tiles);
    albumGroups.append(section);
  }
  document.querySelector("#album-empty").classList.toggle("hidden", hasAlbums);
}

async function loadAlbums() {
  try {
    const catalog = await api("/api/albums");
    manualAlbums = catalog.manual;
    renderAlbumGroups(catalog);
    updateSelectionToolbar();
  } catch (error) {
    showToast(error.message);
  }
}

async function openAlbum(album) {
  currentAlbum = album;
  albumBrowser.classList.add("hidden");
  albumDetail.classList.remove("hidden");
  document.querySelector("#album-title").textContent = album.name;
  const description = album.kind === "manual"
    ? `${album.count} items · ${album.category === "phase" ? "Event or life phase" : "Custom album"}`
    : album.kind === "gps"
      ? `${album.count} items · Rounded GPS area`
      : `${album.count} items`;
  document.querySelector("#album-subtitle").textContent = description;
  document.querySelector("#delete-album").classList.toggle("hidden", album.kind !== "manual");
  try {
    await loadAlbumPhotos();
  } catch (error) {
    showToast(error.message);
  }
}

async function loadAlbumPhotos() {
  if (!currentAlbum) return;
  const query = new URLSearchParams({
    kind: currentAlbum.kind,
    key: currentAlbum.key,
    limit: "500",
  });
  const data = await api(`/api/albums/photos?${query}`);
  renderMediaCards(data.photos, albumPhotoGrid, currentAlbum);
  document.querySelector("#album-photo-empty").classList.toggle("hidden", data.photos.length > 0);
}

async function removeAlbumPhoto(photoId) {
  if (!currentAlbum || currentAlbum.kind !== "manual") return;
  try {
    await api(`/api/albums/${currentAlbum.id}/photos/${photoId}`, { method: "DELETE" });
    currentAlbum.count = Math.max(0, currentAlbum.count - 1);
    await loadAlbums();
    currentAlbum = manualAlbums.find((album) => album.id === currentAlbum.id) || currentAlbum;
    document.querySelector("#album-subtitle").textContent =
      `${currentAlbum.count} items · ${currentAlbum.category === "phase" ? "Event or life phase" : "Custom album"}`;
    await loadAlbumPhotos();
    showToast("Removed from album; original file was not changed");
  } catch (error) {
    showToast(error.message);
  }
}

function openCreateAlbumDialog(fromSelection = false) {
  createAlbumWithSelection = fromSelection;
  albumNameInput.value = "";
  albumCategoryInput.value = "phase";
  createAlbumDialog.showModal();
  albumNameInput.focus();
}

async function addSelectedPhotos(albumId) {
  return api("/api/albums/photos", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      album_id: albumId,
      photo_ids: [...selectedPhotoIds],
    }),
  });
}

async function addSelectionToAlbum() {
  const albumId = Number(albumTarget.value);
  if (!albumId) {
    showToast("Choose an album first");
    return;
  }
  try {
    const result = await addSelectedPhotos(albumId);
    selectedPhotoIds.clear();
    await loadAlbums();
    showToast(
      result.added
        ? `Added ${result.added} items to the album`
        : "Those items are already in the album"
    );
  } catch (error) {
    showToast(error.message);
  }
}

async function createAlbum(event) {
  event.preventDefault();
  const name = albumNameInput.value.trim();
  const fromSelection = createAlbumWithSelection;
  try {
    const album = await api("/api/albums", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, category: albumCategoryInput.value }),
    });
    let added = 0;
    if (fromSelection && selectedPhotoIds.size) {
      const result = await addSelectedPhotos(album.id);
      added = result.added;
      selectedPhotoIds.clear();
    }
    createAlbumDialog.close();
    await loadAlbums();
    showToast(
      added
        ? `Created "${album.name}" with ${added} selected items`
        : `Created "${album.name}"`
    );
  } catch (error) {
    showToast(error.message);
  }
}

async function deleteCurrentAlbum() {
  if (!currentAlbum || currentAlbum.kind !== "manual") return;
  if (!window.confirm(`Delete "${currentAlbum.name}"? Original files will not be changed.`)) {
    return;
  }
  try {
    await api(`/api/albums/${currentAlbum.id}`, { method: "DELETE" });
    currentAlbum = null;
    albumDetail.classList.add("hidden");
    albumBrowser.classList.remove("hidden");
    await loadAlbums();
    showToast("Album deleted; original files were not changed");
  } catch (error) {
    showToast(error.message);
  }
}

function openPhoto(photo) {
  const index = photos.findIndex(item => item.id === photo.id);
  viewerIndex = index >= 0 ? index : 0;
  viewerZoom = 1;
  renderViewer();
  document.querySelector("#photo-dialog").showModal();
}

function renderViewer() {
  const photo = photos[viewerIndex];
  if (!photo) return;
  const content = document.querySelector("#dialog-content");
  content.replaceChildren();
  let media;
  if (photo.media_type === "video") {
    media = document.createElement("video");
    media.controls = true;
    media.preload = "metadata";
    media.src = `/api/photos/${photo.id}/original`;
    media.setAttribute("aria-label", photo.filename);
  } else {
    media = document.createElement("img");
    media.src = `/api/photos/${photo.id}/original`;
    media.alt = photo.filename;
    media.style.transform = `scale(${viewerZoom})`;
  }
  const metadata = document.createElement("div");
  metadata.className = "metadata";
  metadata.innerHTML = [
    ["File", photo.filename], ["Captured", photo.taken_at || "Unknown"],
    ["Camera", photo.camera || "Unknown"],
    ["Dimensions", photo.width && photo.height ? `${photo.width} × ${photo.height}` : "Unknown"],
    ["Location", photo.latitude != null && photo.longitude != null
      ? `${photo.latitude.toFixed(5)}, ${photo.longitude.toFixed(5)}` : "Unknown"],
  ].map(([label, value]) => `<p><strong>${label}</strong>${escapeHtml(String(value))}</p>`).join("");
  content.append(media, metadata);
  document.querySelector("#viewer-position").textContent = `${viewerIndex + 1} of ${photos.length} · ${photo.filename}`;
  document.querySelector("#viewer-prev").disabled = viewerIndex <= 0;
  document.querySelector("#viewer-next").disabled = viewerIndex >= photos.length - 1;
  document.querySelector("#viewer-zoom-reset").textContent = `${Math.round(viewerZoom * 100)}%`;
  document.querySelector("#viewer-zoom-out").disabled = viewerZoom <= 0.25;
  document.querySelector("#viewer-zoom-in").disabled = viewerZoom >= 4;
}

function moveViewer(direction) {
  const video = document.querySelector("#dialog-content video");
  if (video) video.pause();
  const next = viewerIndex + direction;
  if (next < 0 || next >= photos.length) return;
  viewerIndex = next;
  viewerZoom = 1;
  renderViewer();
}

function escapeHtml(value) {
  return value.replace(/[&<>"']/g, character => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;"
  })[character]);
}

function updateFolderRows() {
  const list = document.querySelector("#folder-list");
  const queueActive = latestScanStatus && [
    "queued", "discovering", "scanning", "cancelling",
  ].includes(latestScanStatus.status);
  if (folderStates.length === 0) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = "No folders configured.";
    list.replaceChildren(empty);
    folderRows.clear();
    return;
  }
  list.querySelector(".empty")?.remove();

  folderStates.forEach((folder, index) => {
    let row = folderRows.get(folder.path);
    if (!row) {
      row = document.createElement("div");
      row.className = "folder-row";
      row.dataset.path = folder.path;
      folderRows.set(folder.path, row);
      list.append(row);
    }

    const location = latestScanStatus?.locations?.find(item => item.path === folder.path);
    const scanCountsAvailable = location && [
      "discovering", "scanning", "paused", "cancelling", "cancelled", "completed",
    ].includes(location.status);
    const photos = scanCountsAvailable ? location.photos : folder.photos;
    const videos = scanCountsAvailable ? location.videos : folder.videos;
    const signature = JSON.stringify([
      folder.available,
      scanCountsAvailable ? null : folder.photos,
      scanCountsAvailable ? null : folder.videos,
      location?.status,
      location?.total,
      location?.message,
      queueActive,
    ]);
    if (row.dataset.signature === signature) {
      const countNode = row.querySelector(".folder-counts");
      if (countNode) countNode.textContent = `${photos || 0} photos · ${videos || 0} videos`;
      const progress = row.querySelector(".folder-progress");
      if (progress && location?.total != null) {
        progress.max = Math.max(1, location.total);
        progress.value = location.checked || 0;
      }
      const message = row.querySelector(".folder-message");
      if (message && location) {
        message.textContent = locationProgressLabel(location);
      }
      return;
    }
    row.dataset.signature = signature;
    row.replaceChildren();

    const info = document.createElement("div");
    info.className = "folder-info";
    const path = document.createElement("code");
    path.textContent = folder.path;
    info.append(path);

    const meta = document.createElement("div");
    meta.className = "folder-meta";
    const availability = document.createElement("span");
    availability.className = `folder-status ${folder.available ? "available" : "unavailable"}`;
    availability.textContent = folder.available ? "Available" : "Unavailable";
    meta.append(availability);

    const counts = document.createElement("span");
    counts.className = "folder-counts";
    counts.textContent = `${photos || 0} photos · ${videos || 0} videos`;
    meta.append(counts);
    if (location?.status && location.status !== "waiting") {
      const state = document.createElement("span");
      state.className = "folder-status";
      state.textContent = location.status[0].toUpperCase() + location.status.slice(1);
      meta.append(state);
    }
    info.append(meta);

    if (location && ["discovering", "scanning", "paused", "cancelling"].includes(location.status)) {
      const progress = document.createElement("progress");
      progress.className = "folder-progress";
      if (location.total != null) {
        progress.max = Math.max(1, location.total);
        progress.value = location.checked;
      }
      info.append(progress);
      const message = document.createElement("div");
      message.className = "folder-message";
      message.textContent = locationProgressLabel(location);
      info.append(message);
    } else if (location?.message) {
      const message = document.createElement("div");
      message.className = "folder-message";
      message.textContent = location.message;
      info.append(message);
    }

    const actions = document.createElement("div");
    actions.className = "folder-actions";
    const addAction = (label, action, className = "folder-action") => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = className;
      button.textContent = label;
      button.addEventListener("click", () => runLocationAction(folder.path, action));
      actions.append(button);
      return button;
    };

    const locationStatus = location?.status || "idle";
    if (["discovering", "scanning", "waiting"].includes(locationStatus)) {
      addAction("Pause", "pause");
      addAction("Cancel", "cancel");
    } else if (locationStatus === "paused") {
      const resumeButton = addAction("Resume", "resume");
      if (queueActive) {
        resumeButton.disabled = true;
        resumeButton.title = "Wait for the current scan queue to finish";
      }
      addAction("Cancel", "cancel");
    } else if (locationStatus === "cancelling") {
      addAction("Cancelling...", "cancel").disabled = true;
    } else {
      const action = locationStatus === "cancelled" ? "resume" : "scan";
      const button = addAction(locationStatus === "cancelled" ? "Resume" : "Scan", action);
      if (queueActive) {
        button.disabled = true;
        button.title = "Wait for the current scan queue to finish";
      }
    }
    const removeButton = addAction("Remove", "remove", "remove-folder");
    if (queueActive || ["discovering", "scanning", "waiting", "paused", "cancelling"].includes(locationStatus)) {
      removeButton.disabled = true;
      removeButton.title = queueActive
        ? "Wait for the current scan queue to finish"
        : "Cancel this location before removing it";
    }
    row.append(info, actions);
  });

  const currentPaths = new Set(folderStates.map(folder => folder.path));
  for (const [path, row] of folderRows) {
    if (!currentPaths.has(path)) {
      row.remove();
      folderRows.delete(path);
    }
  }
}

async function loadFolders() {
  const data = await api("/api/config");
  scanInterval = data.scan_interval || "off";
  scanIntervalInput.value = scanInterval;
  folderStates = data.folders || data.paths.map(path => ({
    path, available: true, photos: 0, videos: 0,
  }));
  updateFolderRows();
}

async function runLocationAction(path, action) {
  try {
    if (action === "remove") {
      const data = await api("/api/config");
      await saveFolders(data.paths.filter(folder => folder !== path));
      return;
    }
    await api("/api/scan/location", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path, action }),
    });
    latestScanStatus = null;
    await refreshScanStatus();
  } catch (error) {
    showToast(error.message);
  }
}

async function saveFolders(paths) {
  await api("/api/config", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ paths }),
  });
  await loadFolders();
  showToast("Folder configuration saved");
}

async function refreshScanStatus() {
  try {
    const previousStatus = latestScanStatus?.status;
    const status = await api("/api/scan/status");
    latestScanStatus = status;
    scanButton.disabled = false;
    scanButton.textContent = "Scan Now";
    scanOverview.classList.toggle("hidden", status.status === "idle");
    document.querySelector("#scan-message").textContent = status.message || "Scan status";

    const counts = status.total == null
      ? `${status.discovered || 0} media files found · ${status.photos || 0} photos · ${status.videos || 0} videos`
      : `${status.checked || 0} of ${status.total} checked · ${getScanPercentage(status.checked, status.total, status.status === "completed")}% · ${status.photos || 0} photos · ${status.videos || 0} videos`;
    document.querySelector("#scan-counts").textContent = counts;

    const percentage = getScanPercentage(
      status.checked,
      status.total,
      status.status === "completed",
    );
    scanMini.classList.toggle("hidden", status.status === "idle");
    scanMiniProgress.max = 100;
    if (percentage == null) {
      scanMiniProgress.removeAttribute("value");
      scanMiniPercent.textContent = "--%";
    } else {
      scanMiniProgress.value = percentage;
      scanMiniPercent.textContent = `${percentage}%`;
    }

    const progress = document.querySelector("#scan-progress");
    progress.max = 100;
    if (percentage == null) {
      progress.removeAttribute("value");
    } else {
      progress.value = percentage;
    }
    document.querySelector("#scan-current-folder").textContent =
      status.current_folder ? `Current location: ${status.current_folder}` : "";
    updateFolderRows();

    if (status.status === "completed" && previousStatus !== "completed") {
      await Promise.all([loadPhotos(currentMediaType), loadFolders()]);
    }
  } catch (error) {
    showToast(error.message);
  }
}

async function startAllLocations() {
  try {
    await api("/api/scan", { method: "POST" });
    latestScanStatus = null;
    await refreshScanStatus();
  } catch (error) {
    showToast(error.message);
  }
}

async function loadPhotoMap() {
  const empty = document.querySelector("#map-empty");
  const results = document.querySelector("#map-photo-results");
  try {
    const data = await api("/api/locations");
    document.querySelector("#map-stats").textContent = `${data.total} geotagged photos across ${data.locations.length} areas`;
    empty.classList.toggle("hidden", data.locations.length > 0);
    results.replaceChildren();
    if (!window.L) {
      showToast("Map library could not load. Check your internet connection and refresh.");
      return;
    }
    if (!photoMap) {
      photoMap = L.map("photo-map").setView([20, 0], 2);
      L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
      }).addTo(photoMap);
    }
    mapMarkers.forEach(marker => marker.remove());
    mapMarkers = [];
    const bounds = [];
    for (const area of data.locations) {
      const point = [area.latitude, area.longitude];
      bounds.push(point);
      const marker = L.circleMarker(point, {
        radius: Math.min(22, 7 + Math.log2(area.count) * 2),
        color: "#ffffff", weight: 1, fillColor: "#4c86f7", fillOpacity: 0.85
      }).addTo(photoMap);
      marker.bindTooltip(`${area.count} photos`);
      marker.on("click", () => showMapArea(area, results));
      mapMarkers.push(marker);
    }
    if (bounds.length) photoMap.fitBounds(bounds, { padding: [30, 30], maxZoom: 12 });
    window.setTimeout(() => photoMap.invalidateSize(), 100);
  } catch (error) { showToast(error.message); }
}

function showMapArea(area, results) {
  results.replaceChildren();
  const heading = document.createElement("h2");
  heading.textContent = `${area.count} photos near ${Number(area.latitude).toFixed(2)}, ${Number(area.longitude).toFixed(2)}`;
  results.append(heading);
  const grid = document.createElement("div");
  grid.className = "photo-grid map-photo-grid";
  renderMediaCards(area.photos, grid);
  results.append(grid);
}

document.querySelectorAll(".nav-item[data-view]").forEach(button => {
  button.addEventListener("click", () => {
    document.querySelectorAll(".nav-item").forEach(item => item.classList.remove("active"));
    button.classList.add("active");
    document.querySelectorAll(".view").forEach(view => view.classList.add("hidden"));
    document.querySelector(`#${button.dataset.view}-view`).classList.remove("hidden");
    if (button.dataset.view === "photos" || button.dataset.view === "videos") {
      loadPhotos(button.dataset.view === "videos" ? "video" : "photo");
    } else if (button.dataset.view === "albums") {
      loadAlbums();
    } else if (button.dataset.view === "map") {
      loadPhotoMap();
    } else if (button.dataset.view === "duplicates") {
      loadDuplicates();
      loadSimilarPhotos();
    } else {
      loadFolders();
    }
  });
});

document.querySelector("#duplicate-scan-button").addEventListener("click", async () => {
  try {
    await api("/api/duplicates/scan", { method: "POST" });
    await loadDuplicates();
  } catch (error) { showToast(error.message); }
});

document.querySelector("#similar-scan-button").addEventListener("click", async () => {
  try {
    await api("/api/similar/scan", { method: "POST" });
    await loadSimilarPhotos();
  } catch (error) { showToast(error.message); }
});

document.querySelector("#create-album").addEventListener("click", () => {
  openCreateAlbumDialog();
});
document.querySelector("#create-album-from-selection").addEventListener("click", () => {
  openCreateAlbumDialog(true);
});
createAlbumForm.addEventListener("submit", createAlbum);
document.querySelector("#cancel-create-album").addEventListener("click", () => {
  createAlbumDialog.close();
});
addToAlbumButton.addEventListener("click", addSelectionToAlbum);
document.querySelector("#clear-selection").addEventListener("click", () => {
  selectedPhotoIds.clear();
  document.querySelectorAll(".photo-select").forEach(checkbox => {
    checkbox.checked = false;
  });
  updateSelectionToolbar();
});
document.querySelector("#back-to-albums").addEventListener("click", () => {
  currentAlbum = null;
  albumDetail.classList.add("hidden");
  albumBrowser.classList.remove("hidden");
});
document.querySelector("#delete-album").addEventListener("click", deleteCurrentAlbum);

document.querySelector("#add-folder").addEventListener("click", async () => {
  const folder = window.prompt("Enter an absolute folder path:");
  if (!folder) return;
  const data = await api("/api/config");
  await saveFolders([...data.paths, folder]);
});

scanIntervalInput.addEventListener("change", async () => {
  const requestedInterval = scanIntervalInput.value;
  try {
    const data = await api("/api/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scan_interval: requestedInterval }),
    });
    scanInterval = data.scan_interval;
    scanIntervalInput.value = scanInterval;
    showToast(
      scanInterval === "off"
        ? "Automatic scanning turned off"
        : `Automatic scanning set to ${scanIntervalInput.selectedOptions[0].textContent}`
    );
  } catch (error) {
    scanIntervalInput.value = scanInterval;
    showToast(error.message);
  }
});

sizeInput.addEventListener("input", () => setThumbnailScale(Number(sizeInput.value)));
document.querySelector("#size-smaller").addEventListener("click", () => {
  setThumbnailScale(thumbnailScale - 5);
});
document.querySelector("#size-larger").addEventListener("click", () => {
  setThumbnailScale(thumbnailScale + 5);
});

document.querySelector("#toggle-sidebar").addEventListener("click", () => {
  setSidebarCollapsed(!document.body.classList.contains("sidebar-collapsed"));
});

scanButton.addEventListener("click", startAllLocations);

searchInput.addEventListener("input", () => {
  window.clearTimeout(searchInput.timer);
  searchInput.timer = window.setTimeout(() => loadPhotos(currentMediaType), 180);
});

for (const input of [dateFromInput, dateToInput, cameraFilterInput]) {
  input.addEventListener("input", () => {
    window.clearTimeout(input.filterTimer);
    input.filterTimer = window.setTimeout(() => loadPhotos(currentMediaType), 180);
  });
}
document.querySelector("#clear-filters").addEventListener("click", () => {
  searchInput.value = "";
  dateFromInput.value = "";
  dateToInput.value = "";
  cameraFilterInput.value = "";
  loadPhotos(currentMediaType);
});
document.querySelector("#viewer-prev").addEventListener("click", () => moveViewer(-1));
document.querySelector("#viewer-next").addEventListener("click", () => moveViewer(1));
document.querySelector("#viewer-zoom-in").addEventListener("click", () => { viewerZoom = Math.min(4, viewerZoom + 0.25); renderViewer(); });
document.querySelector("#viewer-zoom-out").addEventListener("click", () => { viewerZoom = Math.max(0.25, viewerZoom - 0.25); renderViewer(); });
document.querySelector("#viewer-zoom-reset").addEventListener("click", () => { viewerZoom = 1; renderViewer(); });
document.addEventListener("keydown", event => {
  const dialog = document.querySelector("#photo-dialog");
  if (!dialog.open || event.target.matches("input, textarea, select")) return;
  if (event.key === "ArrowLeft") moveViewer(-1);
  else if (event.key === "ArrowRight") moveViewer(1);
  else if (event.key === "+" || event.key === "=") { viewerZoom = Math.min(4, viewerZoom + 0.25); renderViewer(); }
  else if (event.key === "-") { viewerZoom = Math.max(0.25, viewerZoom - 0.25); renderViewer(); }
  else if (event.key === "0") { viewerZoom = 1; renderViewer(); }
});

document.querySelector("#close-dialog").addEventListener("click", () => {
  document.querySelector("#photo-dialog").close();
});

document.querySelector("#photo-dialog").addEventListener("close", () => {
  const video = document.querySelector("#dialog-content video");
  if (video) video.pause();
});

setThumbnailScale(thumbnailScale);
setSidebarCollapsed(localStorage.getItem("pictureorg-sidebar-collapsed") === "true");
loadFolders();
loadPhotos("photo");
loadAlbums();
refreshScanStatus();
window.setInterval(refreshScanStatus, 1000);
