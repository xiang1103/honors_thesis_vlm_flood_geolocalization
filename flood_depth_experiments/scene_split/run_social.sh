#!/usr/bin/env bash
# Social-media-view labels for flood shots not yet labelled, in the FOREGROUND --
# the weekly cron step after the shot scan (scraping/video_scraping/run_weekly.sh,
# added 2026-11-18). Two passes, each on the freest GPU (>= 58 GiB free, else
# that pass skips the week), each exiting without loading the model when it has
# nothing to do:
#
#   1. scene_filter.py      direct / studio / through glass ... for new shots
#   2. viewpoint_filter.py  social-media view yes / no for new flood shots, then
#                           export_social_shots.export() rewrites
#                           data/youtube_social_shots.json + its metadata
#
#   flood_depth_experiments/scene_split/run_social.sh
#   tail scrape_data/logs/social-view-weekly.log
set -u
cd "$(dirname "$0")/../.."
PY=/home/liu47/conda_envs/newEnv_local/bin/python3
export HF_HUB_DISABLE_PROGRESS_BARS=1   # no "Loading weights" bars in the log (transformers reads this too)
LOG=scrape_data/logs/social-view-weekly.log
mkdir -p scrape_data/logs scrape_data/experiments/flood_depth
exec >>"$LOG" 2>&1
exec 9>scrape_data/experiments/flood_depth/.run_social.lock
flock -n 9 || { echo "$(date -Is) another run_social.sh is running; exiting"; exit 1; }
if pgrep -u "$(id -un)" -f "scene_split/(scene_filter|viewpoint_filter).py" > /dev/null; then
    echo "$(date -Is) a scene / viewpoint labelling run is already going (by hand?); exiting"
    exit 1
fi

echo "$(date -Is) scene filter"
"$PY" flood_depth_experiments/scene_split/scene_filter.py > /dev/null
rc1=$?
echo "$(date -Is) scene filter exit $rc1; social view"
"$PY" flood_depth_experiments/scene_split/viewpoint_filter.py | tail -n 1
rc2=${PIPESTATUS[0]}
echo "$(date -Is) social view exit $rc2"
[ "$rc1" -eq 0 ] && [ "$rc2" -eq 0 ]
