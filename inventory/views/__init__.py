"""
Re-export every view so `from . import views` + `views.home_view` in urls.py
keeps working unchanged.
"""
from .auth import *        # noqa: F401,F403
from .catalog import *     # noqa: F401,F403
from .customers import *   # noqa: F401,F403
from .dashboard import *   # noqa: F401,F403
from .hr import *          # noqa: F401,F403
from .sales import *       # noqa: F401,F403
from .shop import *        # noqa: F401,F403
from .stock import *       # noqa: F401,F403
from .order_cancel import *   # noqa: F401,F403