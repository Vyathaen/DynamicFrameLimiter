"""Adaptive Frame Limiter (AFL): a driver-level adaptive frame cap for AMD GPUs.

The cap is enforced by Radeon Chill (Min FPS == Max FPS) through ADLX, not by a
process hook, so changing it does not hitch the game the way an RTSS profile
reload does.
"""

__version__ = "0.2.0"

# One name, used by the window title, the command line and the folder holding the
# learned figures and the settings snapshot. The app was called
# AdaptiveFrameCap until 0.2, so `afc.adlx_chill` migrates that folder on first
# use: a rename must not cost a player what the loop learned about their game.
APP_NAME = "Adaptive Frame Limiter"
DATA_FOLDER = "AdaptiveFrameLimiter"
LEGACY_DATA_FOLDER = "AdaptiveFrameCap"
