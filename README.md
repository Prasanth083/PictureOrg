# PictureOrg 1.9.14 – Local Photo and Video Organizer

PictureOrg is a local photo and video organizer. Release notes below are listed from oldest to newest.

## PictureOrg 1.4 – Places view

This release builds on PictureOrg 1.3 and adds a Places view for photos with embedded GPS coordinates.

### What's new
- New Places navigation view with an interactive map.
- Photo GPS coordinates are read from the existing local SQLite index; no original media files are modified.
- Nearby coordinates are grouped into rounded map areas, with photo counts and up to eight sample photos per area.
- Selecting a map marker displays thumbnails for that area.
- Map data is served by the local PictureOrg server through `/api/locations`.

### Privacy and connectivity
Photo coordinates remain in the local PictureOrg database and are not uploaded by the application API. The interactive map uses Leaflet from unpkg and map tiles from OpenStreetMap. Loading map tiles reveals the requested map area to the tile provider and requires an internet connection. The Places view will explain this limitation in the UI. For a fully offline map, a locally hosted tile source can be added in a later release.

### Upgrade
1. Stop PictureOrg.
2. Back up the existing project folder, especially `data/`.
3. Extract this release over the application files, preserving the existing `data/` directory.
4. Start with `Run.bat`.
5. Open **Places**. Only photos with embedded GPS coordinates appear.

No database migration is required for this feature. Existing exact and visually similar duplicate detection is retained.


## PictureOrg 1.4.1 – Upgrade note

This ZIP has a flat project root. Extract its contents into the folder you intend to run,
so `app.py`, `Run.bat`, and `static/` are directly inside that folder. Do not run a
nested older `PictureOrg_1.1_Phase1` folder.

The Places navigation item is included in `static/index.html`. If it is missing,
the browser/server is almost certainly loading an older project directory or cached
frontend. Stop all PictureOrg windows, start `Run.bat` from this extracted folder,
then hard-refresh the browser (Ctrl+F5).

If a video is damaged or incomplete, PictureOrg now creates a neutral "Preview
unavailable" thumbnail instead of raising an exception that breaks the gallery API.


## PictureOrg 1.5 – Smart Albums
- Adds dynamic **On this day** memories using capture month/day, across all years.
- Adds **Recently added**, based on media indexed in the last 30 days.
- These collections are database queries; they do not copy or move original files.
- Existing manual albums, year/month/folder/GPS groupings remain available.


## PictureOrg 1.5.1 – Smart Album loading fix
Fixes validation of the On this day smart-album key (MM-DD), which previously
rejected valid dates and prevented that collection from loading. If an album
request fails, the album browser now remains visible and displays an error.


## 1.5.3 Gallery layout improvement

The photo and video galleries now use a responsive masonry-style multi-column layout. Thumbnail cards retain each image's natural aspect ratio, so portrait and landscape media no longer leave large empty row gaps. Existing selection, viewer, video badges, and album actions are unchanged.


## 1.5.4 – graceful shutdown and gallery size controls

- Ctrl+C now stops the local server cleanly without printing a Python traceback.
- Run.bat no longer pauses for an extra keypress after a normal server exit.
- The gallery preview-size control is more visible and explicitly labelled.
- Default preview columns are more compact; use the minus/plus buttons or slider to adjust thumbnail size.
- Masonry previews continue to preserve each image's aspect ratio.

On Windows, use Ctrl+C in the server console to stop PictureOrg. Ctrl+Z is not the console interrupt command.

## 1.5.5 – gallery thumbnail sizing fix

Fixes the masonry column-width CSS declaration. The previous declaration used a percentage in `column-width`, which browsers can reject as invalid and fall back to a single full-width column. The thumbnail-size slider now controls actual gallery column widths in both the photo timeline and month groups; each thumbnail continues to preserve its intrinsic aspect ratio.


## Version 1.5.6 – Timeline masonry layout correction

- Fixed the outer timeline container inheriting masonry multi-column rules, which nested timeline sections into columns and left most of the page empty.
- Kept masonry columns only on each month group, so photos flow across the full available width.
- Increased the minimum thumbnail column width so the smallest slider setting remains comfortably readable.


## Version 1.5.7 – Adaptive Mosaic Gallery

- Replaced equal-width CSS columns with a responsive CSS grid mosaic.
- Wide images can span additional columns; portrait images remain narrower.
- Tile heights are calculated from each thumbnail's natural aspect ratio.
- The layout reflows on browser resize and continues to use the preview-size slider.
- Original media files and database records are not modified.


## Version 1.6.0 – Local People / Face Grouping (initial)

- Adds a People page and a manual face-scan action.
- Uses the bundled OpenCV YuNet detector and SFace recognizer ONNX models.
- Face detection and embeddings run locally; no face data is uploaded.
- Stores face boxes, embeddings, person groups, and user-assigned names in additive SQLite tables.
- Existing media files and existing database tables are preserved.
- Names can be assigned or changed from the People page.
- Initial grouping is automatic and should be reviewed; false matches are possible.
- Requirements now include opencv-python and numpy.

### Face model tuning
The initial values are in `app.py`:
- `FACE_DETECTION_SCORE = 0.85`
- `FACE_MATCH_THRESHOLD = 0.363`
- Minimum detected face dimensions: 40 x 40 pixels (in `run_face_scan`).

A higher match threshold creates more conservative groups (fewer false merges, but more split identities). A lower threshold groups more aggressively (more recall, but increased risk of mixing people).


## Version 1.6.1 – Face Scan Import Fix

- Fixed missing `cv2` and `numpy` imports that caused the face scan worker to crash.
- Added a worker-level exception handler so unexpected scan failures are reported in the People page instead of appearing only as an unhandled thread traceback.
- The ONNX model files are intentionally NOT included in this ZIP.

### Required face models
Create a `models` folder beside `app.py` and place these two files inside it:
- `face_detection_yunet_2023mar.onnx`
- `face_recognition_sface_2021dec.onnx`

Keep your already-downloaded model files; do not download them again.

### Dependencies
Run `Install.bat` to install `opencv-python` and `numpy` along with the existing dependencies.


## Version 1.7.0 – People Review, Face Crops and CPU Benchmark

- People cards now use cropped detected faces rather than full-photo thumbnails.
- Open a person to review each detected face crop alongside its source-photo thumbnail.
- Split an individual face into a new person group, or merge a whole group into another person.
- Face matching now uses a more conservative threshold and compares both individual stored examples and a group centroid. Existing groups are not automatically rewritten; run a fresh face scan to apply the updated matching behavior.
- Large photos are resized to a maximum 1600-pixel detection edge on CPU; recognition still uses the original image for face alignment.
- Added a CPU benchmark for the current YuNet + SFace pair using up to 30 indexed photos. It reports detection time per photo and recognition time per face.
- Replaced deprecated naive UTC timestamps with timezone-aware UTC timestamps.
- No model files are included. Existing `models` folder and database must be copied into the upgraded app folder.

### Upgrade notes
1. Stop the old PictureOrg server.
2. Extract this ZIP into a new folder.
3. Copy the old `data` folder and existing `models` folder into the new folder.
4. Run `Install.bat`, then `Run.bat`.
5. Open People and run **Benchmark CPU** before starting a full rescan.

The benchmark measures the current model pair only. A fair alternative-model comparison requires a candidate model pair with compatible licensing and model files; none is silently downloaded or bundled. Face groups are suggestions, not verified identities. Review and correct them with merge/split.

## PictureOrg 1.7.1 – Persistent face-correction memory

This maintenance release adds a local correction-memory layer to People:
- Splitting a face stores its embedding as a positive example for the new person and a negative example for the person it was split from.
- Future scans use saved positive examples and respect strong negative examples, so corrected identities are less likely to be merged again.
- Merging people carries their saved positive examples and correction relationships into the surviving person.
- Correction memory is stored in the existing SQLite database (`face_feedback`) and survives rescans. It is not neural-network retraining; SFace remains the feature extractor.
- The People progress line reports how many face corrections are saved.

The database change is additive and is applied automatically at startup. Back up `data/pictureorg.db` before upgrading. Existing models remain external: keep your current `models` folder; no ONNX models are included in this ZIP.

## PictureOrg 1.7.2 – Gallery loading and toolbar refinements
- Photos and Videos initially load up to 500 items, then fetch another 100 when scrolling near the bottom. This continues until all matching items are loaded.
- Search is compact and searches filenames and paths; the separate camera filter has been removed.
- Added sorting by filesystem modification time (newest first) or filename (A–Z).
- Kept the Preview size label and slider controls.
- Removed the small scan progress bar from the toolbar; the percentage remains beside Scan Now. The detailed scan progress section remains available below the toolbar.
- API pagination uses limit/offset; the database index and original media remain unchanged.


## PictureOrg 1.7.3 – Compact gallery toolbar
- Keeps the 500-item initial Photos/Videos batch and automatically loads 100 more near the bottom on every subsequent scroll.
- Adds a small explicit Search button while retaining instant search as you type.
- Removes the Preview size label; the thumbnail-size slider and +/- controls remain.
- Removes the camera filter (filename/path search remains).
- Keeps sorting by filesystem modification date (newest to oldest) and filename (A–Z).
- Keeps a simple 100% indicator immediately beside Scan Now; removes the inline toolbar progress display. Detailed scan status remains available in the scan status section.
- No database schema changes, no model files bundled, and original media files are untouched.


## PictureOrg 1.7.4 – Responsive compact toolbar
- Keeps search, date range, sort, thumbnail-size controls, Scan Now and the 100% indicator on one compact row at normal desktop widths.
- Shortens search placeholder and sort choices; narrows the sort control and date inputs.
- Retains the existing thumbnail-size slider and percentage display.
- Makes the toolbar wrap only on narrower windows/mobile layouts.
- Fixes mosaic sizing after browser zoom/window resize: wide images are prevented from creating implicit grid columns, column spans are clamped to the available grid tracks, and card dimensions are recalculated after resize.
- No database changes; no model files included; originals untouched.


## PictureOrg 1.7.5 – Gallery overlap prevention and refresh
- Adds a compact refresh button immediately after the 100% toolbar indicator. It reloads the app page and re-fetches the current gallery data.
- Reduces the effective thumbnail column width to 75% of the previous setting while preserving the slider preference.
- Replaces the masonry row-span layout with a regular responsive CSS grid using each image's intrinsic aspect ratio and automatic row sizing. This avoids overlapping cards during lazy image loading, scroll appends, and browser zoom changes.
- No database changes; no ONNX models included; original media untouched.


## PictureOrg 1.7.6 – In-place refresh and grid restoration
- Refresh button now reloads data for the active section instead of reloading the browser page; Photos/Videos stay on their current section and filters/sort are retained.
- People, Albums, Map, Duplicates and other sections refresh their corresponding data without navigating away.
- Restores a full-width responsive multi-column gallery grid with a minimum 180px card width.
- Keeps the non-masonry, intrinsic-height layout to prevent image cards from overlapping.
- No database changes; no ONNX models included; original media untouched.


## PictureOrg 1.7.7 – Gallery width and wrapping correction
- Replaces the gallery's grid-track layout with a wrapping flex-row layout for photo, video and album thumbnail collections.
- Cards use a consistent responsive width and wrap across the full available content width instead of collapsing into a single left-side column.
- Keeps intrinsic image heights and non-masonry positioning to prevent overlap during lazy loading and scrolling.
- Preserves in-place refresh behavior from 1.7.6.
- No database changes; no ONNX models included; original media untouched.


## PictureOrg 1.7.8 – Thumbnail zoom restored
- Reconnects the thumbnail-size slider and +/- controls to the flex-wrapped gallery card width.
- Uses the live `--thumbnail-size` CSS variable for both Photos and Videos, preserving the 75%-scaled size range.
- Keeps responsive wrapping and intrinsic image heights to avoid overlap.
- No database changes; no ONNX models included; original media untouched.


## PictureOrg 1.7.9 – Row Blocks gallery and expanded zoom
- Implements gallery option 4: balanced rows of three cards, alternating the wide feature image between the left and right sides.
- Applies to Photos, Videos and photo collections rendered through the shared gallery renderer.
- Thumbnail zoom range is now 0–150%; fresh installs default to 50%.
- 50% starts compact; 100% is twice the base width/row height; 150% provides a larger, near-full visual preview.
- Existing saved zoom preference is retained and clamped to the new 0–150% range.
- Keeps 500 initial items, 100-item infinite-scroll batches, in-place refresh and non-overlapping row layout.
- No database changes; no ONNX models included; original media untouched.


## PictureOrg 1.8.0 – Masonry gallery and zoom redesign
- Switches Photos and Videos to option 1: mixed-height masonry columns with responsive column width, preserving image aspect ratios.
- Uses CSS columns with break-inside protection rather than JavaScript row-span calculations, to avoid card overlap during lazy loading and infinite-scroll appends.
- Thumbnail slider range is 0–100%, default 50%.
- Zoom mapping is nonlinear: 50% is 120px column width; 100% is 480px (4x the 50% width).
- Removes the toolbar refresh button; navigation and current-view behavior are otherwise unchanged.
- Keeps 500 initial items and 100-item infinite-scroll batches.
- No database changes; no ONNX models included; original media untouched.


## PictureOrg 1.8.1 – Bulk People corrections
- Keeps the gallery thumbnail zoom default at 50% (existing saved zoom preference remains respected).
- Moves face split/merge actions from individual face cards into a People detail toolbar.
- Adds a checkbox to each detected face and a Select all control.
- Adds “Split selected to new person”: all selected faces move into one newly created person group, with persistent split feedback for each face embedding.
- Adds “Merge selected into…”: selected faces move together to the chosen existing person, with persistent positive correction feedback.
- Removes per-face action buttons; selecting faces and using the toolbar is now the single workflow.
- Existing one-person merge and single-face split APIs remain for compatibility.
- No database schema changes; no ONNX models included; original media untouched.


## PictureOrg 1.8.2 – Person IDs and full merge picker
- Displays each person's numeric ID before photo/face counts, e.g. `21 - 3 photos · 3 faces`, including after renaming.
- Replaces the truncated/typed-ID merge prompt with an in-page destination dropdown listing every other person.
- Each destination option includes ID, name (or Person ID fallback), photo count and face count.
- Requires an explicit destination selection and a separate “Move selected faces” action.
- No database changes; no ONNX models included; existing bulk split/merge corrections preserved.

## PictureOrg 1.9.0 – Advanced Albums
- Manual albums now support editable descriptions, custom cover photos, and nested parent/child organization. Parent deletion safely promotes child albums to the top level.
- Album cards display chosen covers; each item in a manual album can be selected as its cover.
- Bulk removal removes selected media from an album only. It never deletes or moves the original media files.
- Smart album groups now include all videos and face-recognized people; existing On this day, Recently added, date, folder and GPS groupings remain available.
- GPS/location albums continue to use embedded coordinates locally; no geocoding service or cloud dependency is introduced.
- Album slideshow advances through the currently loaded album items every three seconds and can be stopped from the viewer toolbar or by closing the viewer.
- Database migration is additive: new nullable/defaulted album metadata columns are added without replacing existing albums, memberships, people, faces, feedback or media records.
- No ONNX models included. Original media is never modified.

## PictureOrg 1.9.1 – automatic cleanup of long-missing media
- A media file that disappears from a scanned folder is marked `missing=1` and hidden from normal previews, as before.
- The first time it is marked missing, PictureOrg records `missing_since`. Repeated scans do not reset this date.
- When the record has been missing for at least seven days, PictureOrg removes its database row and generated thumbnail on application startup or after a successfully completed folder scan.
- Cleanup also removes related album membership, face detections and similar-photo grouping rows, and clears album cover references. Album records and unrelated media remain intact.
- If the original file is found again within the seven-day grace period, PictureOrg restores it and clears `missing_since`.
- Existing missing records from older databases start their seven-day grace period when this version is first launched; their age is not guessed.
- Original media files are never deleted, moved or modified. Only PictureOrg's own thumbnail cache is removed.


## PictureOrg 1.9.2 – Wi-Fi / local network access
- The server now listens on all local network interfaces so phones, tablets and other computers on the same LAN can connect.
- Run.bat checks for a dedicated Windows Firewall rule and requests administrator approval once when the rule is missing. The rule allows TCP port 41731 from the local subnet only, on the Private network profile, and is limited to this installation's Python executable.
- Run.bat continues to start the server if firewall approval is cancelled or unavailable; local access still works, but Windows may block other devices.
- The server console displays the local PC URL and detected LAN IPv4 address(es).
- No router port forwarding or public internet exposure is configured. Do not use this unauthenticated server on public/shared Wi-Fi: devices permitted on the same LAN may be able to browse and download indexed media.
- If Windows classifies the Wi-Fi as a Public network, LAN access remains blocked by design until the network is changed to Private or firewall policy is deliberately adjusted.
- No database migration or media changes. Existing features, database records, thumbnails, face models and original media are preserved.

## PictureOrg 1.9.3 – Year/month thumbnail storage

- Stores generated photo/video thumbnails under `data/thumbnails/YYYY/MM/` using the media capture date.
- Media without a usable capture date is stored under `data/thumbnails/unknown-date/`.
- Adds a `thumbnail_path` database column containing a path relative to the thumbnail cache; image bytes remain ordinary JPEG files, not SQLite BLOBs.
- On upgrade, existing flat thumbnail JPEGs are moved into the new folders without regenerating them, and database paths are updated.
- Thumbnail regeneration, date changes and the seven-day missing-file cleanup now use the stored relative paths.
- Original media, photo IDs, album memberships, People data, face corrections, duplicate data and other user records are preserved.
- The migration does not rescan original media. Keep a backup of `data/pictureorg.db` and `data/thumbnails` before upgrading.

## PictureOrg 1.9.4 – Capture-date thumbnail migration fix

- Correctly recognizes camera EXIF dates in `YYYY:MM:DD` format, as well as `YYYY-MM-DD` and `YYYY/MM/DD` formats.
- Re-evaluates existing `thumbnail_path` values on startup and moves thumbnails previously placed in `unknown-date/` into the correct year/month directory when the database contains a usable capture date.
- The migration is safe to run repeatedly, updates only thumbnail cache files and the thumbnail path column, and does not regenerate thumbnails or rescan original media.
- Records without a valid capture year/month remain under `unknown-date/`.

## PictureOrg 1.9.5 – Date-organized face thumbnail cache

- Face-crop thumbnails used an intermediate date-based layout under `data/thumbnails/faces/YYYY/MM/`, with undated crops under `faces/unknown-date/`.
- Version 1.9.6 replaces this layout with stable face-ID paths and migrates existing crops without regenerating them.


## PictureOrg 1.9.6 – ID-based face thumbnail storage
- Face-crop thumbnails are stored separately under `data/thumbnails/faces/` using stable face-record IDs, for example `faces/face_123.jpg`. Face crops are not grouped by date.
- On startup, existing flat face crops and the intermediate 1.9.5 `faces/<year>/<month>/` or `faces/unknown-date/` layout are consolidated into the ID-based folder without regenerating images.
- Face IDs, people assignments, embeddings, corrections, and source media are unchanged.
- The seven-day missing-file cleanup removes the corresponding ID-based face-cache files.
- No new database migration is required; the cache path is deterministically derived from the face-record ID.


## PictureOrg 1.9.7 – Person-organized face thumbnails
- Face-crop cache files are organized by current People group: `data/thumbnails/faces/persons/person_<person_id>/face_<face_id>.jpg`.
- Face detections without a valid person assignment use `data/thumbnails/faces/unassigned/face_<face_id>.jpg`.
- The database face-record ID remains the identity; person folders are only a cache organization strategy.
- Startup migration consolidates existing flat ID-based and intermediate date-based face caches into the current person folders without regenerating crops.
- Single-face split, bulk split, bulk move and whole-person merge move existing cached crops to the destination folder.
- Face records, person IDs, embeddings, feedback/correction history and original media are preserved. No face rescan is required.
- No ONNX models included.


## PictureOrg 1.9.8 – Thumbnail storage reconciliation
- Reconciles regular photo/video thumbnail files against each photo's database ID and current capture date on startup. Misfiled cache files are moved into the correct `YYYY/MM` folder; the database `thumbnail_path` is corrected.
- If the database capture date is missing or invalid, PictureOrg checks the original image's embedded EXIF capture date and restores a valid date when available. It does not substitute the Windows file-modified timestamp, which could misdate copied or edited photos.
- Records with no recoverable capture date remain in `unknown-date/` and are counted in the reconciliation report.
- Reconciles face crops by face-record ID and current person assignment into `faces/persons/person_<person_id>/face_<face_id>.jpg` or `faces/unassigned/`.
- Face-crop files without a matching face record are preserved under `faces/orphaned/` for inspection; they are not silently deleted.
- Writes `data/thumbnail_reconciliation_report.json` with counts for moved, recovered, missing, undated and orphaned thumbnails. Startup also prints a concise summary.
- The migration is repeatable and moves existing cache files rather than regenerating them. It does not rescan the library or modify original media, photo IDs, albums, People assignments, embeddings or correction history.
- Back up `data/pictureorg.db` and `data/thumbnails` before upgrading. No ONNX models are included.


## PictureOrg 1.9.9 – Faster thumbnail reconciliation
- Fixes a scalability issue in 1.9.8: the previous reconciliation recursively searched the entire thumbnail tree separately for each photo and face.
- Builds a filename index with a single directory walk per reconciliation phase, then matches records using indexed lookups.
- Prints progress at startup while indexing and after each 1,000 photo/face records.
- Keeps the 1.9.8 date recovery, person-organized face folders, orphan preservation, and JSON report behavior.
- Does not regenerate thumbnails, rescan media, or modify original files.

## PictureOrg 1.9.10 – Paginated gallery loading
- Photos and videos load 250 items per page instead of continuously appending items while scrolling.
- Previous and Next controls navigate between pages; search, date filters and sorting return to page 1.
- The API indicates whether a following page exists without loading it into the browser.
- Preserves the 1.9.9 thumbnail reconciliation, Wi-Fi access and other existing features.

## PictureOrg 1.9.11 – Gallery page item count
- Photos and Videos show the current page number and actual number of loaded items in the view heading.
- Loading and request-error states are also shown next to the page count.

## PictureOrg 1.9.12 – Configurable gallery page size
- Settings allows choosing 50, 100, 250 or 500 items per Photos/Videos page.
- The preference is saved in browser local storage and applies on the next gallery load.

## PictureOrg 1.9.13 – Viewer zoom and navigation layout
- Photo zoom stays within a scrollable media frame instead of overflowing over the viewer and metadata.
- Viewer navigation controls wrap on narrow screens so both arrow buttons remain visible.

## PictureOrg 1.9.14 – Viewer close-button placement
- Moves the close button into the viewer toolbar after navigation controls, preventing it from overlapping the Next arrow.
