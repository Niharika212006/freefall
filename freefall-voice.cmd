@echo off
rem Launch Freefall in continuous live voice mode (no per-step confirmation prompts).
rem Speak a full command, pause ~1 second when done, and wait for it to finish.
rem Say "exit" or press Esc twice quickly to stop at any time.
setlocal
freefall run --live --voice --loop --no-confirm --yes-live %*
