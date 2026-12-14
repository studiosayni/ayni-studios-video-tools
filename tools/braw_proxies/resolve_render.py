# Run with the Resolve connection's run_script tool, timeout 600, again and again until 'finished' is True.
# Parameters
PROJECT_NAME = 'Example proxies 2026-03-14'
TARGET = '/tmp/braw-proxy-staging'               # a local folder; finish.py moves the files to the batch
BITRATE = 3000                                   # kb/s
WAIT = 560                                       # seconds of rendering per run, a little under the timeout

import time
project = resolve.GetProjectManager().GetCurrentProject()
assert project.GetName() == PROJECT_NAME

def all_tl():
    return [project.GetTimelineByIndex(i) for i in range(1, project.GetTimelineCount() + 1)]

t0 = time.monotonic()
log = []
finished = False
while time.monotonic() - t0 < WAIT:
    st = project.GetRenderWithQuickExportStatus()
    js = st.get('JobStatus')
    if js == 'Rendering':
        time.sleep(1)
        continue
    tls = all_tl()
    cur = [t for t in tls if t.GetName().startswith('R ')]
    if cur:                                      # the render this or the last run started has ended
        t = cur[0]
        n = t.GetName()[2:]
        t.SetName(('D ' if js == 'Render Complete' else 'F ') + n)
        log.append([n, st.get('TimeTakenToRenderInMs') if js == 'Render Complete' else 'FAILED ' + str(st)])
        continue
    pending = sorted([t for t in tls if t.GetName()[:2] not in ('D ', 'R ', 'F ')], key=lambda t: t.GetName())
    if not pending:
        finished = True
        break
    t = pending[0]
    n = t.GetName()
    project.SetCurrentTimeline(t)
    t.SetName('R ' + n)
    st = project.RenderWithQuickExport('H.264 Master', {'TargetDir': TARGET, 'CustomName': n, 'VideoQuality': BITRATE})
    if st.get('JobStatus') == 'Render Failed':
        t.SetName('F ' + n)
        log.append([n, 'FAILED to start ' + str(st)])
    else:
        time.sleep(1)
tls = all_tl()
count = {'done': 0, 'rendering': 0, 'failed': 0, 'pending': 0}
for t in tls:
    count[{'D ': 'done', 'R ': 'rendering', 'F ': 'failed'}.get(t.GetName()[:2], 'pending')] += 1
if finished:
    resolve.GetProjectManager().SaveProject()
done_frames = sum(t.GetEndFrame() - t.GetStartFrame() for t in tls if t.GetName().startswith('D '))
result = {'finished': finished, 'counts': count, 'done_frames': done_frames, 'failed': [l for l in log if 'FAILED' in str(l[1])], 'last': log[-2:]}
