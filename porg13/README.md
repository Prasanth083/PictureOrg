# PictureOrg 1.4 – Places / Interactive Photo Map

This release builds on PictureOrg 1.3 and adds a Places view for photos with embedded GPS coordinates.

## What's new
- New Places navigation view with an interactive map.
- Photo GPS coordinates are read from the existing local SQLite index; no original media files are modified.
- Nearby coordinates are grouped into rounded map areas, with photo counts and up to eight sample photos per area.
- Selecting a map marker displays thumbnails for that area.
- Map data is served by the local PictureOrg server through `/api/locations`.

## Privacy and connectivity
Photo coordinates remain in the local PictureOrg database and are not uploaded by the application API. The interactive map uses Leaflet from unpkg and map tiles from OpenStreetMap. Loading map tiles reveals the requested map area to the tile provider and requires an internet connection. The Places view will explain this limitation in the UI. For a fully offline map, a locally hosted tile source can be added in a later release.

## Upgrade
1. Stop PictureOrg.
2. Back up the existing project folder, especially `data/`.
3. Extract this release over the application files, preserving the existing `data/` directory.
4. Start with `Run.bat`.
5. Open **Places**. Only photos with embedded GPS coordinates appear.

No database migration is required for this feature. Existing exact and visually similar duplicate detection is retained.
