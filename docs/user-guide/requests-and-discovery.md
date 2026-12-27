---
title: Requests and discovery
description: Request movies and TV shows in Cinebarn, follow their status, and discover upcoming and trending titles with Coming Soon, Trending and Calendar.
---

# Requests and discovery

## Request a title

Open **Find**, search, and add the title to Radarr (movies) or Sonarr (TV). You can also add from Coming Soon, Trending, or any title detail view. Pick the quality profile when you add.

!!! note
    By default any signed-in user can add a title. If your admin has turned off auto-approve for your account, the request is held as pending until an admin or request manager decides. If email is set up and you have not opted out, you get an email with the decision. Your admin may also set a request quota; at the limit you see a clear error.

## My Requests

**Requests** lists what you asked for and its live status: requested, downloading, or available. Status is worked out against the local library and Radarr/Sonarr. When a request becomes available you get one email, if your admin has set up email and your account has an address. Turn it off with "Email me when my requests are ready" on the same page.

If your request needs approval, adding a title shows "Request sent for approval" and it appears under Requests as **Pending approval**. A declined request shows **Declined** with the reason, if one was given.

## Discover

- **Coming Soon** lists upcoming movie releases and new TV series premieres for the next 30, 60, 90 or 120 days, with cast and trailers. Movies show whether the release is theatrical or streaming.
- **Trending** shows what is popular right now, independent of release date.
- **Calendar** shows the release calendar for titles that Radarr and Sonarr already track.

Discovery data comes from TMDb, so it needs an admin to enter a TMDb key. The detail sheet closes on the phone back swipe, Escape, the close button, a backdrop tap or any route change.
