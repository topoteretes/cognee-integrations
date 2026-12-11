"""Run one hook script with the stand-ins of SDK-2026a first on the import path.

``python run_hook.py <script> [args...]``: as ``python <script>``, except that a
module of this folder is found before the plugin's own of the same name
(``_enola``, which the plugin has and SDK-2026a adds to).
"""

import os
import runpy
import sys

script = os.path.abspath(sys.argv[1])
os.environ["REVIEW_TEST_SCRIPTS"] = os.path.dirname(script)
sys.argv = [script, *sys.argv[2:]]
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.dirname(script)]
runpy.run_path(script, run_name="__main__")
