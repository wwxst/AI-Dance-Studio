# Changelog

## 0.2.0 - 2026-12-03

- Load the root `.env` automatically for local development.
- Add anonymous HttpOnly session isolation for uploads, jobs, preview, and downloads.
- Enforce per-IP hourly generation limits using SQLite.
- Validate image signatures and decode images before accepting uploads.
- Normalize photos (EXIF orientation, max 1536px, JPEG quality 88) before sending them to Grok.
- Preserve the base dance prompt when users add extra instructions.
- Enforce the 720p maximum for Grok 1.5 reference-to-video/group generation.
- Correct single-photo output-ratio messaging: image-to-video follows the source image ratio.
- Remove reliance on the undocumented `/videos/{request_id}/content` fallback; use the `video.url` returned by the status endpoint.
- Mark video replacement and image generation as unavailable until their model workflows are implemented and verified.
- Handle upstream HTTP/network errors as failed submissions instead of leaving jobs stuck in `SUBMITTING`.
- Add basic tests for prompt references, image validation, and price calculations.

## Known limitations

- No live Sub2API credentials were available during review; real provider generation has not been tested.
- Single-person dancing is prompt-driven and does not reproduce exact choreography frame by frame.
- Three-person dance quality and identity consistency still require model-output testing.
- Reference-video person replacement is disabled; the public Grok video-edit API does not establish photo-based identity replacement.
- This is still an MVP, not a production SaaS: no account system, payments, credit ledger, admin console, distributed queue, or lifecycle cleanup.
