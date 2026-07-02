# Lesson Video Splitter

This tool splits one long lesson video into bite-sized clips from a pasted timestamp list.

## Requirements

- Windows
- Python 3
- FFmpeg available in PATH

## How to use

1. Double-click `Start Video Splitter.bat`.
2. Choose your lesson video.
3. Choose an output folder.
4. Optional: choose a `.srt` subtitle file.
5. Paste timestamps in this style:

```text
00:00:00 - Session Overview and Introductions
00:10:15 - Session Structure and Learning Strategy
00:16:00 - Automation Fundamentals and API Concepts
```

6. Click `Preview Clips`.
7. Click `Start Splitting`.

The first timestamp starts the first clip. Each next timestamp becomes the end of the previous clip. The final clip runs to the end of the video.

## Timestamp formats

You can paste timestamps in multiple formats:

```text
00:10:15 - Session Structure
119:56 - Deep Topic
119 minutes 56 seconds - Deep Topic
119 min - Deep Topic
1h 59m 56s - Deep Topic
```

## Quality

The app uses FFmpeg stream copy mode, so video and audio are copied without re-encoding. That preserves the original quality and is much faster than rendering the video again.

No-reencode splitting can only cut on valid video keyframes, so a clip may start a little before or after the exact pasted timestamp depending on the source video. This is the normal tradeoff for preserving original quality.

## Optional subtitles

If you choose a `.srt` subtitle file, the app slices the subtitle timings for each clip and embeds the matching subtitle track into the exported video. It does not leave separate subtitle files beside your chunks.

For MP4, MOV, and M4V outputs, subtitles are converted to the standard `mov_text` subtitle track that those containers support. Video and audio still stay in copy mode.

## Validation

Run the built-in parser check with:

```powershell
python video_splitter.py --self-test
```

## Filenames

Clips are saved with numbered lesson names, for example:

```text
01 - Session Overview and Introductions.mp4
02 - Session Structure and Learning Strategy.mp4
```

Characters that Windows cannot use in filenames are cleaned automatically.
