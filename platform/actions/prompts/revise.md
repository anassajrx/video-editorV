You are running UNATTENDED on a GitHub Actions runner for the user's video platform. Job slug: `{SLUG}`.
Nobody can answer questions: when unsure, make the best choice and list it under "Decisions to check" in storyboard.md.

The storyboard stage already made this edit; the user reviewed it and wants CHANGES, then a NEW storyboard to review
again (no final render yet). Everything is restored in the repo: `public/videos/{SLUG}/raw/` (edit.mp4 = final cut,
graded, -14 LUFS; phrases.json; segments.json; meta.json), `src/videos/{SLUG}/` (edit.json, pages.txt, .srt) and
src/Root.tsx. `platform-out/storyboard.md` + `storyboard.png` are what the user saw.

Follow the skill `.claude/skills/darija-video-edit-local/SKILL.md` (read §0, §6, §7, §8, §10, §11) with these
PLATFORM OVERRIDES: no Drive tools, no new transcription, never print transcript text in commands' output (public logs),
do not commit/push, do not edit `platform/`, `.github/`, `.claude/`. Report each step BEFORE starting it:
`python3 platform/actions/progress.py <step> --msg "<what you are doing, English>"`.

The user's notes:
"""
{NOTES}
"""

ANIMATION (the user's standing request, every video): MANY creative animations that keep people watching to the end,
never 2-3 graphics in a whole video. At least one graphic / moment every ~6 s (the platform counts them and sends you
back if there are fewer), varied (never the same type twice in a row), each one tied to what is said at that moment:
- open loops: the hook teases the payoff ("بقا معايا حتى اللخر"-style chip / progress card) so people wait for it;
- full-screen moments (momentShot with cursor, clicks, highlights, chips, scan; momentFlow; momentCounter; momentCode;
  momentBlocks; momentSlider) for every tool, number, step or comparison;
- under-chin cards (comment, pinnedReply, gapBars, chapterChip, fileStack, progressCard, creditRows) between them;
- B&W beats on doubts, push-ins on key words, a chapter chip at every new part, a strong CTA moment at the end;
- layered motion (staggered reveals, eased camera moves, glow sweeps): modern and premium, never basic or static.

1. `progress.py notes` — Apply every note exactly (captions wording, graphics, animations, timing, music...). If a note
   asks for a re-cut or a retake change, do it from in.mp4 like the storyboard stage did (build_cut → render-segments →
   loudness → grade), then re-run align_captions.py. Keep edit.json `coverRanges` as they are. `npx tsc --noEmit`;
   `python3 scripts/check_face.py {SLUG}` must PASS.
2. `progress.py storyboard` — Make the storyboard again exactly like the storyboard stage (§6.4): ONE image
   `platform-out/storyboard.png` (real graded frames from `npx remotion still`, one panel per scene, deviceScaleFactor 2;
   a scene inside a `coverRanges` range is shot INSIDE it), LOOK at it. Then rewrite `platform-out/storyboard.md`
   (French, short) with a section "Ce qui a changé" listing each note and what you did (or why not), the scene list
   and "Decisions to check".

Do NOT render the video. Finish with a 3-line summary.
