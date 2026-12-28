# scripts/daily-video — daily quick-lesson video builder

Builds the narrated **quick lesson** video for one day's digest
(`content/latest/YYYY-MM-DD.mdx`), modeled on the hyperscale-prep Learn
(Socratic) builder: 1280×720 dark slide cards, Kokoro TTS narration
(`af_heart`), and a "Pause and think" countdown after each question.

## Pipeline

```
scripts/video-specs/DATE.yaml ──check──▶ schema (date, beats, diagram files)
                              ──render─▶ scripts/video-work/DATE/{slides/, narration.wav, captions.vtt,
                                          script.txt, poster.png, daily-DATE.mp4}
                              ──stage──▶ public/videos/DATE-poster.png, public/videos/DATE.vtt
                              ──upload─▶ GitHub Release asset daily-DATE.mp4 (tag daily-videos-v1)
                              ──verify─▶ release URL HTTP 200, ffprobe, size matches local, captions == script
```

## Commands

```bash
# write scripts/video-specs/2026-12-01.yaml (copy scripts/video-specs/example.yaml), then:
scripts/daily-video check  2026-12-01
scripts/daily-video ship   2026-12-01     # check + render + stage poster/VTT + upload + verify + print MDX snippet
#   paste the printed <video> snippet into content/latest/2026-12-01.mdx
git add content/latest public/videos scripts/video-specs && git commit && git push   # direct to main
scripts/daily-video verify 2026-12-01 --live   # after the deploy: also page, poster and VTT return 200
```

The target can be a date (looks in `scripts/video-specs/`) or a path to any `.yaml`, `.yml` or `.json` spec.

Other commands: `render`, `build` (render + stage + snippet, no upload), `publish`
(stage + upload + verify an existing render), `upload`, `snippet`.
Add `--no-upload` to `ship`/`publish` to skip the release.

Runs are idempotent: TTS is cached per sentence in `scripts/video-work/DATE/tts/`, and uploads use `--clobber`.
The release `daily-videos-v1` is created automatically if it is missing.

## Spec format

```yaml
date: 2026-12-01            # YYYY-MM-DD; may be omitted when the file is named DATE.yaml
title: "Short lesson title" # used on the title card and in the MP4 metadata

beats:                      # "video:" is also accepted
  - slide: title            # the key may be "slide", "type" or "kind"
    heading: "..."          # optional, defaults to title
    sub: "..."              # optional subtitle
    say: "Welcome ..."      # narration
  - slide: question
    q: "Question shown on screen?"
    say: "First question. Question shown on screen?"   # optional, defaults to q
    pause: 6                # countdown seconds, 0-30 (default 6)
  - slide: answer
    heading: "..."
    bullets: ["...", "..."] # 3-5 short bullets
    say: "..."
  - slide: diagram          # optional
    heading: "..."
    image: images/latest/2026-12-01-orbit-topology.png   # path under public/ (PNG, JPG, or SVG)
    caption: "..."          # optional, one line
    say: "..."
  - slide: recap
    heading: "Remember"
    bullets: ["...", "..."]
    say: "..."
```

`points` is also accepted (a bullets slide with an optional `kicker:` label).
Markdown links, bold and backticks are stripped from on-screen text and narration.
A typical quick lesson is a title, two or three question → answer pairs, one diagram, and a recap, about 1–3 minutes.

Diagrams: paths are relative to `public/` (`public/...` and `/self-assembly-lab/...` prefixes are accepted).
SVG figures are rasterized with cairosvg (installed in the TTS venv on the box) or `rsvg-convert`.
Credit open-license figures in the caption, and label self-drawn sketches as illustrations.

## Settings (env)

| Var | Default | Meaning |
|---|---|---|
| `LEARN_TTS_HOME` | `/home/box/learn-tts` | Kokoro venv, models, Inter fonts |
| `LEARN_VOICE` | `af_heart` | Kokoro voice |
| `LEARN_SPEED` | `1.0` | Speech rate |
| `DAILY_RELEASE_TAG` | `daily-videos-v1` | Release holding the MP4s |
| `DAILY_GH_REPO` | `caretak3r/self-assembly-lab` | GitHub repo |

`scripts/video-lexicon.yaml` optionally fixes pronunciation (e.g. arXiv → "archive"). It only affects the audio; captions keep the written form.

`gh` is called with `GITHUB_TOKEN`/`GH_TOKEN` removed from its environment, so it uses the stored `gh` login.

## Video format

1280×720 H.264 (CRF 28, stillimage) + AAC 64 kbps mono, loudness-normalized, `+faststart`, with a soft `mov_text` caption track.
The page serves the same captions as a same-origin WebVTT `<track>`.

`scripts/video-work/` is a gitignored build cache. Everything in it can be rebuilt from the spec.
The MP4 itself is not committed; it lives on the release.
