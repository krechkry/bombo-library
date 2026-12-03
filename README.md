# Bombo Library

Free music and sound effects for the BOMBOCUT video editor. Every file is **CC0 or public domain, as composition
and as recording, in the US and in the EU**, so it can stay in an exported video. No credit needed, no account.

Published at **https://krechkry.github.io/bombo-library/**:

- `manifest.json`: every file with its license record (below)
- `audio/<id>.m4a`: the files (AAC)
- `report.md`: what the last build kept and what it left out, and why
- `starter.json`: the small set BOMBOCUT carries inside the app, so the library works with no internet

## Where the files come from

Nothing is uploaded by hand. A GitHub Action (`.github/workflows/build.yml`, runs on every change of
`sources.json` and once a month) downloads every source in `sources.json`, checks its license, converts it and
publishes the result on GitHub Pages. The audio is never committed to this repo.

| Source | What | License check |
|---|---|---|
| [OpenGameArt](https://opengameart.org) (Kenney packs and other CC0 packs) | sound effects, some music | the page's License(s) field must say **CC0**; a license file in a zip that names another license drops the zip |
| [Wikimedia Commons](https://commons.wikimedia.org) (Musopen and other recordings of classical music and ragtime) | music | recording: **CC0**, or public domain released by the performer (PD-author, PD-self, PD-Musopen, PD-release). Files that are only public domain in the US (US government, old recordings) are left out. Composition: only pieces picked by name in `sources.json` (no arrangements or mashups), composer died more than 70 years ago |

Not used: Pixabay, Sonniss, BBC, Incompetech (CC BY), Jamendo, Internet Archive 78s. FreePD went offline in 2026.
Freesound CC0 files can be added later (their download needs an API key).

## Manifest

```json
{
  "version": 1,
  "generated": "2026-12-03",
  "items": [
    {
      "id": "oga-kenney-interface-sounds-click-001",
      "title": "Click 1",
      "kind": "sfx",
      "category": "UI",
      "pack": "Kenney Interface Sounds",
      "author": "Kenney",
      "license": "CC0-1.0",
      "licenseURL": "https://creativecommons.org/publicdomain/zero/1.0/",
      "source": "https://opengameart.org/content/interface-sounds",
      "sourceFile": "https://opengameart.org/sites/default/files/kenney_interfaceSounds.zip",
      "flagged": false,
      "duration": 0.214,
      "bpm": null,
      "file": "audio/oga-kenney-interface-sounds-click-001.m4a",
      "bytes": 4210,
      "checked": "2026-12-03"
    }
  ]
}
```

- `kind`: `music` or `sfx`. `license`: `CC0-1.0` or `Public domain` (nothing else gets in).
- `flagged`: a famous classical piece. It is public domain, but platform bots (Content ID and similar) sometimes
  flag it by mistake; the app says so next to it.
- `checked`: the day the license was last checked (every build checks again).

## Adding a source

Add the OpenGameArt page or the Commons category to `sources.json`. The build keeps only what passes the license
check; everything else is listed in `report.md`. To try it locally: `python3 tools/build.py --limit 2` (needs ffmpeg).

## License

The scripts, the manifest and this text: CC0 1.0 (`LICENSE`). Each audio file: the license given for it in the
manifest (CC0 or public domain). "BOMBOCUT" is a reserved name of the app, not part of this library.
