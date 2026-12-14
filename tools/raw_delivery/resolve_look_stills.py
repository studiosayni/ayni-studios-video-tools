# Look test: saves one still of every timeline of a small test project, with a label in the file name, so two or more
# looks can be laid side by side for the user before the long render. Set a look in the project, run this with a LABEL, change
# the look, run it again with another LABEL. Run it with the Resolve connection's run_script tool, or in a shell.
# Parameters: set every one for the job. An example is on each line.
PROJECT_NAME = ''                # the look test project; it must be the open one.   e.g. 'Example delivery look test'
LABEL = ''                       # names this look in the file names, e.g. '3' for the third look of the test
OUT = ''                         # folder for the PNG stills (made if missing)
SECONDS = 20                     # how far into each clip the still is taken
FRAME_RATE = ''                  # of the project.                                   e.g. '29.97'

import os, time
try:
    resolve                                      # the run_script tool gives it
except NameError:                                # in a shell
    import sys
    sys.path.append('/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules')
    import DaVinciResolveScript
    resolve = DaVinciResolveScript.scriptapp('Resolve')
assert PROJECT_NAME and LABEL and OUT and FRAME_RATE, 'set the parameters at the top of this file first'
OUT = os.path.expanduser(OUT)
os.makedirs(OUT, exist_ok=True)
project = resolve.GetProjectManager().GetCurrentProject()
assert project.GetName() == PROJECT_NAME, 'open the look test project first'
resolve.OpenPage('color')
NOM = round(float(FRAME_RATE))                   # frame labels per timecode second (non-drop)


def tc_add(tc, n):
    h, m, s, f = map(int, tc.replace(';', ':').split(':'))
    t = ((h * 60 + m) * 60 + s) * NOM + f + n
    return f'{t // (3600 * NOM):02d}:{t // (60 * NOM) % 60:02d}:{t // NOM % 60:02d}:{t % NOM:02d}'


result = []
for i in range(1, project.GetTimelineCount() + 1):
    tl = project.GetTimelineByIndex(i)
    project.SetCurrentTimeline(tl)
    last = tl.GetEndFrame() - tl.GetStartFrame() - 1
    tc = tc_add(tl.GetStartTimecode(), min(round(SECONDS * float(FRAME_RATE)), max(last, 0)))
    tl.SetCurrentTimecode(tc)
    time.sleep(2)                                # the viewer needs a moment to draw the frame
    path = os.path.join(OUT, f'{tl.GetName()}_{LABEL}.png')
    ok = project.ExportCurrentFrameAsStill(path)
    result.append([tl.GetName(), tc, bool(ok), os.path.exists(path)])
    print(result[-1])
