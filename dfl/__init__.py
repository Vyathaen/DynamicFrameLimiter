"""Dynamic Frame Limiter (DFL): a driver-level frame cap that follows the scene.

The cap is enforced by Radeon Chill (Min FPS == Max FPS) through ADLX, not by a
process hook, so changing it does not hitch the game the way an RTSS profile
reload does.
"""

__version__ = "0.3.1"

# One name, used by the window title, the command line and the folder holding the
# learned figures and the settings snapshot. The app has been called
# AdaptiveFrameCap and AdaptiveFrameLimiter, so `dfl.adlx_chill` migrates those
# folders on first use: a rename must not cost a player what the loop learned
# about their game, or a snapshot that still has their driver settings in it.
APP_NAME = "Dynamic Frame Limiter"
DATA_FOLDER = "DynamicFrameLimiter"
LEGACY_DATA_FOLDERS = ("AdaptiveFrameCap", "AdaptiveFrameLimiter")
