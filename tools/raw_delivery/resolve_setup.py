# Makes the delivery project: one timeline per camera clip, at the delivery size, with the camera original tone-mapped to
# Rec.709 and one look on every clip. Run it with the Resolve connection's run_script tool, or in a shell
# (python3 resolve_setup.py). Ask the user before opening Resolve. See README.md beside this file.
# Parameters: set every one for the job. An example is on each line.
PROJECT_NAME = ''                # must not exist yet.            e.g. 'Example delivery 4K 2026-03-14'
CARD = ''                        # folder with the .braw files.   e.g. '/Volumes/<card>'
CLIP_PATTERN = r''               # the clips to deliver.          e.g. r'A001_0314\d{4}_C\d{3}\.braw$'
WIDTH, HEIGHT = '', ''           # the delivery frame.            e.g. '3240', '2160' (the whole 3:2 open-gate frame, 2160 high)
FRAME_RATE = ''                  # as the camera writes it.       e.g. '29.97' (non-drop; never '29.97 DF')
LOOK_CDL = None                  # a CDL on node 1 of every clip, or None for the tone-mapped picture as it comes.
#                                  e.g. a light shadow lift: {'NodeIndex': '1', 'Slope': '1 1 1', 'Offset': '0 0 0', 'Power': '0.9 0.9 0.9', 'Saturation': '1.05'}
# Colour: DaVinci YRGB Color Managed by hand, DaVinci Wide Gamut timeline, DaVinci tone mapping to Rec.709 Gamma 2.4.
# This is what gives a normal picture from the flat Film look of the BRAW. Change it only for another delivery colour space.
COLOR = [('colorScienceMode', 'davinciYRGBColorManagedv2'), ('isAutoColorManage', '0'), ('rcmPresetMode', 'Custom'),
         ('separateColorSpaceAndGamma', '0'), ('colorSpaceTimeline', 'DaVinci WG/Intermediate'), ('colorSpaceOutput', 'Rec.709 Gamma 2.4'),
         ('inputDRT', 'DaVinci'), ('outputDRT', 'DaVinci'), ('useInverseDRT', '1')]

import os, re
try:
    resolve                                      # the run_script tool gives it
except NameError:                                # in a shell
    import sys
    sys.path.append('/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules')
    import DaVinciResolveScript
    resolve = DaVinciResolveScript.scriptapp('Resolve')
assert PROJECT_NAME and CARD and CLIP_PATTERN and WIDTH and HEIGHT and FRAME_RATE, 'set the parameters at the top of this file first'
pm = resolve.GetProjectManager()
pm.SaveProject()                                 # the project that is open now closes when the new one is made
assert PROJECT_NAME not in pm.GetProjectListInCurrentFolder(), 'a project of this name exists; choose another name'
files = sorted(os.path.join(CARD, n) for n in os.listdir(CARD) if re.match(CLIP_PATTERN, n))
assert files, 'no file in CARD fits CLIP_PATTERN'
project = pm.CreateProject(PROJECT_NAME)
assert project
for k, v in [('timelineResolutionWidth', WIDTH), ('timelineResolutionHeight', HEIGHT), ('timelinePixelAspectRatio', 'square'),
             ('timelineFrameRate', FRAME_RATE), ('timelineInputResMismatchBehavior', 'scaleToFit')] + COLOR:
    assert project.SetSetting(k, v), k
pool = project.GetMediaPool()
pool.SetCurrentFolder(pool.GetRootFolder())
items = pool.ImportMedia(files) or []
bad = []
for c in sorted(items, key=lambda c: c.GetName()):
    name = c.GetName().rsplit('.', 1)[0]
    tl = pool.CreateTimelineFromClips(name, [{'mediaPoolItem': c}])
    if not tl or not tl.SetStartTimecode(c.GetClipProperty('Start TC')):
        bad.append(name)
        continue
    if LOOK_CDL and not tl.GetItemListInTrack('video', 1)[0].SetCDL(LOOK_CDL):
        bad.append(name + ' (look not set)')
pm.SaveProject()
tls = [project.GetTimelineByIndex(i) for i in range(1, project.GetTimelineCount() + 1)]
frames = sum(t.GetEndFrame() - t.GetStartFrame() for t in tls)
result = {'files': len(files), 'imported': len(items), 'timelines': len(tls), 'bad': bad, 'minutes': round(frames / float(FRAME_RATE) / 60, 1),
          'size': [tls[0].GetSetting('timelineResolutionWidth'), tls[0].GetSetting('timelineResolutionHeight')] if tls else None,
          'color': [project.GetSetting(k) for k in ('colorSpaceTimeline', 'colorSpaceOutput', 'inputDRT', 'outputDRT')]}
print(result)
