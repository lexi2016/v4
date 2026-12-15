"""Render a portable LaunchAgent. Registration is deliberately separate."""
from pathlib import Path
import plistlib
import re
import sys
from .drive import BASE,require

LABEL='com.top200.w7.mac209.'


def config(lane, release, python):
    require(lane in ('am','pm') and re.fullmatch('[a-f0-9]{12}',release),'BAD_RELEASE')
    relative=Path(python).relative_to(Path.home()).as_posix()
    require(re.fullmatch(r'[\w /.\-]+',relative) and '..' not in relative.split('/'),'BAD_PYTHON')
    runtime=(BASE/'releases'/release).relative_to(Path.home()).as_posix()
    command = (f'cd "$HOME/{runtime}" && exec "$HOME/{relative}" '
               f'-B -m ops.w7_mac.run {lane}')
    if lane=='am':
        command=command.replace('ops.w7_mac.run am','ops.w7_mac.morning')
    times=([(8,25),(8,29)] if lane=='am' else
           [(8,0),(8,15),(8,20),(8,24),(8,27),(8,28),(16,30),(17,30)])
    return dict(Label=LABEL+lane,ProgramArguments=['/bin/sh','-c',command],
                EnvironmentVariables=dict(TZ='Asia/Shanghai',PYTHONDONTWRITEBYTECODE='1',
                                          PYTHONNOUSERSITE='1'),
                RunAtLoad=False,KeepAlive=False,ProcessType='Background',
                StartCalendarInterval=([dict(Weekday=w,Hour=h,Minute=m)
                    for w in range(1,6) for h,m in times] +
                    ([dict(Hour=21,Minute=30),dict(Hour=23,Minute=30)] if lane=='am' else [])))


if __name__=='__main__':
    sys.stdout.buffer.write(plistlib.dumps(config(sys.argv[1],sys.argv[2],sys.executable)))
