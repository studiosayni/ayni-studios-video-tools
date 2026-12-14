# Quick-exports every pending timeline of the delivery project, one at a time. Progress lives in the timeline names:
# 'R name' is rendering, 'D name' is done, 'F name' failed. Stop it and start it again at any time; it goes on where it was.
# In a shell (python3 resolve_render.py, best in the background) it runs until every timeline is done. With the Resolve
# connection's run_script tool set WAIT to 560 and timeout 600, and run it again and again until 'finished' is True.
# Parameters: set every one for the job. An example is on each line.
PROJECT_NAME = ''                # the project resolve_setup.py made; it must be the open one.   e.g. 'Example delivery 4K 2026-03-14'
TARGET = ''                      # a local staging folder; finish.py makes the MP4s from it.     e.g. '~/Movies/example-delivery-staging'
BITRATE = 0                      # kb/s.                                                         e.g. 60000 (the files come out at about 61 Mb/s)
LIMIT = 0                        # most clips to start in one run; 0 for no limit (a first test: 2)
WAIT = 0                         # seconds of rendering per run; 0 runs until all are done (shell). Under run_script: 560
PRESET = 'H.264 Master'          # the quick export preset; it writes .mov

import json, os, time
try:
    resolve                                      # the run_script tool gives it
except NameError:                                # in a shell
    import sys
    sys.path.append('/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules')
    import DaVinciResolveScript
    resolve = DaVinciResolveScript.scriptapp('Resolve')
assert PROJECT_NAME and TARGET and BITRATE, 'set the parameters at the top of this file first'
TARGET = os.path.expanduser(TARGET)
os.makedirs(TARGET, exist_ok=True)
pm = resolve.GetProjectManager()
project = pm.GetCurrentProject()
assert project.GetName() == PROJECT_NAME, 'open the delivery project first'
resolve.OpenPage('deliver')


def all_tl():
    return [project.GetTimelineByIndex(i) for i in range(1, project.GetTimelineCount() + 1)]


t0 = time.monotonic()
log = []
started = 0
finished = False
while not WAIT or time.monotonic() - t0 < WAIT:
    st = project.GetRenderWithQuickExportStatus()
    js = st.get('JobStatus')
    if js == 'Rendering':
        time.sleep(2)
        continue
    tls = all_tl()
    cur = [t for t in tls if t.GetName().startswith('R ')]
    if cur:                                      # the render this or the last run started has ended
        t = cur[0]
        n = t.GetName()[2:]
        t.SetName(('D ' if js == 'Render Complete' else 'F ') + n)
        log.append([n, st.get('TimeTakenToRenderInMs') if js == 'Render Complete' else 'FAILED ' + str(st)])
        print(json.dumps(log[-1] + [round((time.monotonic() - t0) / 60, 1)]), flush=True)
        continue
    pending = sorted([t for t in tls if t.GetName()[:2] not in ('D ', 'R ', 'F ')], key=lambda t: t.GetName())
    if not pending:
        finished = True
        break
    if LIMIT and started >= LIMIT:
        break
    t = pending[0]
    n = t.GetName()
    project.SetCurrentTimeline(t)
    t.SetName('R ' + n)
    st = project.RenderWithQuickExport(PRESET, {'TargetDir': TARGET, 'CustomName': n, 'VideoQuality': BITRATE})
    started += 1
    if st.get('JobStatus') == 'Render Failed':
        t.SetName('F ' + n)
        log.append([n, 'FAILED to start ' + str(st)])
        print(json.dumps(log[-1]), flush=True)
    else:
        time.sleep(2)
tls = all_tl()
count = {'done': 0, 'rendering': 0, 'failed': 0, 'pending': 0}
for t in tls:
    count[{'D ': 'done', 'R ': 'rendering', 'F ': 'failed'}.get(t.GetName()[:2], 'pending')] += 1
pm.SaveProject()
done_frames = sum(t.GetEndFrame() - t.GetStartFrame() for t in tls if t.GetName().startswith('D '))
result = {'finished': finished, 'counts': count, 'done_frames': done_frames, 'failed': [l for l in log if 'FAILED' in str(l[1])], 'last': log[-2:],
          'minutes': round((time.monotonic() - t0) / 60, 1)}
print('SUMMARY', json.dumps(result), flush=True)
