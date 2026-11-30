"""froggy-cam-view: headless self-test against local fakes (no Pi, no window)."""
import importlib.machinery
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

TOOL = Path(__file__).resolve().parents[1] / 'bin/froggy-cam-view'


def load():
    loader = importlib.machinery.SourceFileLoader('froggy_cam_view', str(TOOL))
    spec = importlib.util.spec_from_loader('froggy_cam_view', loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_split_jpegs_keeps_partial_tail():
    mod = load()
    jpg = b'\xff\xd8\xff\xdb\x00\x04\xff\xd9\xff\xda\x00\x02\x12\xff\x00\x34\xff\xd9'
    frames, rest = mod.split_jpegs(jpg + jpg[:7])
    assert frames == [jpg]
    assert rest == jpg[:7]


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='needs ffmpeg')
def test_self_test_passes():
    r = subprocess.run([sys.executable, str(TOOL), '--self-test'], text=True,
                       capture_output=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr
    for name in ('offline', 'no_camera', 'streaming'):
        assert f'PASS {name}' in r.stdout
