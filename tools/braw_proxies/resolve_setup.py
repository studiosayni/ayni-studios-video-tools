# Run with the Resolve connection's run_script tool (not in a shell). Makes the proxy project and one timeline per clip.
# Parameters
PROJECT_NAME = 'Example proxies 2026-03-14'      # must not exist yet
CARD = '/Volumes/<card>'                         # folder that holds the .braw files
CLIP_PATTERN = r'A001_0314\d{4}_C\d{3}\.braw$'   # which clips of the card belong to this batch
WIDTH, HEIGHT = '768', '512'                     # 3:2 open gate. For 17:9 use 904x480; never 720x480 (non-square pixels)
FRAME_RATE = '29.97'                             # non-drop, as the camera writes it

import re
pm = resolve.GetProjectManager()
assert PROJECT_NAME not in pm.GetProjectListInCurrentFolder(), 'a project of this name exists; choose another name'
project = pm.CreateProject(PROJECT_NAME)
assert project
for k, v in [('timelineResolutionWidth', WIDTH), ('timelineResolutionHeight', HEIGHT), ('timelinePixelAspectRatio', 'square'),
             ('timelineFrameRate', FRAME_RATE), ('timelineInputResMismatchBehavior', 'scaleToFit'),
             ('colorScienceMode', 'davinciYRGBColorManagedv2'), ('isAutoColorManage', '1'), ('rcmPresetMode', 'SDR')]:
    assert project.SetSetting(k, v), k
pool = project.GetMediaPool()
folder = pool.GetRootFolder()
pool.SetCurrentFolder(folder)
pool.ImportMedia([CARD])
clips = sorted([c for c in folder.GetClipList() if re.match(CLIP_PATTERN, c.GetName())], key=lambda c: c.GetName())
bad = []
for c in clips:
    name = c.GetName().rsplit('.', 1)[0]
    tl = pool.CreateTimelineFromClips(name, [{'mediaPoolItem': c}])
    if not tl or not tl.SetStartTimecode(c.GetClipProperty('Start TC')):
        bad.append(name)
pm.SaveProject()
tls = [project.GetTimelineByIndex(i) for i in range(1, project.GetTimelineCount() + 1)]
frames = sum(t.GetEndFrame() - t.GetStartFrame() for t in tls)
result = {'clips': len(clips), 'timelines': len(tls), 'bad': bad, 'minutes': round(frames / float(FRAME_RATE) / 60, 1),
          'size': [tls[0].GetSetting('timelineResolutionWidth'), tls[0].GetSetting('timelineResolutionHeight'), tls[0].GetSetting('timelinePixelAspectRatio')] if tls else None}
