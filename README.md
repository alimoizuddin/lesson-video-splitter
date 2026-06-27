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
4. Paste timestamps in this style:

```text
00:00:00 - Session Overview and Introductions
00:10:15 - Session Structure and Learning Strategy
00:16:00 - Automation Fundamentals and API Concepts
```

5. Click `Preview Clips`.
6. Click `Start Splitting`.

The first timestamp starts the first clip. Each next timestamp becomes the end of the previous clip. The final clip runs to the end of the video.

## Quality

The app uses FFmpeg stream copy mode, so video and audio are copied without re-encoding. That preserves the original quality and is much faster than rendering the video again.

No-reencode splitting can only cut on valid video keyframes, so a clip may start a little before or after the exact pasted timestamp depending on the source video. This is the normal tradeoff for preserving original quality.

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
