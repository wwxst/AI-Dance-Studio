# P4B — Local template editor (mock only)

Adds source-version details, asset previews, ZIP export, revision editing with optional dance/music/cover replacements, and job detail inspection. The editor only creates a newer immutable draft; old versions remain intact and existing jobs keep their snapshots. Approval is not inherited. Uses existing package validation, asset size limits, local session guard and fixed paths. Upload body consists of bounded, ordered dance/music/cover byte segments with explicit lengths; no persistent staging or new database schema. No cloud, model or paid-mode changes.

Run the P4A local web command and open the template editor. Choose a source version, read it, change fields or replace/remove optional assets, save a higher version. ZIP export refers to the loaded source; load the new version to export it. Job details expose a selected subset of metadata, not filesystem paths, remote URLs or credentials.

HTTP integration test covers revision, immutable source, malformed body, optional media, export, job snapshot and stale source hash. CI and manual browser acceptance are not asserted by this note. Browser support for MOV playback depends on codec; package validation remains independent.
