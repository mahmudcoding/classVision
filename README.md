# ClassVision

Class attendance from one classroom camera, built as a research prototype. People are saved
with a few face pictures and their face embeddings (512 numbers each): automatically when the
camera meets a new face (you name them later), or by hand. A weekly timetable says which course is
in which room and when; at those times a class starts and ends by itself, and everyone in the
course the camera recognises at least once during the class is marked **present** (with the time
first seen); the rest are **absent**. Anyone not in the running class's course shows as *Unknown*
and is not recorded in its attendance.

## Run it

**ClassVision.app**: open it from Applications, Launchpad or Spotlight (drag it to the Dock to keep it
there). It starts the server, opens the dashboard in its own window and asks for camera access the
first time. Closing the window stops everything. Logs: ClassVision menu › Show Server Log.
After changing the code, rebuild and reinstall the app with `./macos/build.sh`
(the app runs the code from this folder, so keep the folder where it is).

### From Terminal

Needs a Mac with Apple Silicon (works elsewhere on the CPU), Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
cd ~/Projects/classVision
uv sync                       # first time only
uv run python -m backend      # start from Terminal (see below)
```

Open http://127.0.0.1:8000. The first start downloads the face models (~280 MB).

Or double-click `start.command` in Finder: it opens Terminal, starts the server and opens the dashboard.

**Start it from Terminal (or iTerm).** macOS gives the camera to the app the server was started
from; the first time it asks "Terminal would like to access the camera": click **Allow**. If you
missed it: System Settings › Privacy & Security › Camera › turn Terminal on, then restart.

## iPhone as the camera (Continuity Camera)

ClassVision.app opens the iPhone itself through Apple's camera framework (OpenCV cannot see
Continuity Camera devices since macOS 14) and passes the frames to the server.

1. iPhone XR or newer, signed in to the same Apple Account as the Mac.
2. iPhone: Settings › General › AirPlay & Continuity › Continuity Camera on. Wi‑Fi and Bluetooth on,
   Personal Hotspot off.
3. Most reliable: connect the iPhone to the Mac with a cable (tap *Trust* on the phone).
4. Put it on a stand, landscape, screen locked, back camera facing the room.
5. Check that macOS offers it: FaceTime › Video menu should list the iPhone camera.
6. In ClassVision: **Camera › Change**, then pick the iPhone.

To pause the iPhone camera, tap **Pause** on the phone (or quit ClassVision). Tapping **Disconnect**
removes the iPhone as a camera until you connect it to the Mac with a cable once.

Plan B: any phone app that streams MJPEG over HTTP works too: paste its URL
(e.g. `http://172.20.10.1:8080/video`) in **Camera › Change**, in the stream address box. On university Wi‑Fi that
blocks devices from seeing each other, connect the Mac to the phone's hotspot.

## Live demo (5 minutes)

1. **People**: with *Save new faces* on, everyone the camera sees clearly for a couple of seconds is
   saved as *Person N* with face pictures; click one to type the name. *Same person as…* merges two
   entries of one person, × removes a wrong picture. **Add person** adds someone by hand (name, then
   the camera takes their face).
2. **Courses**: add a course, e.g. `SE-301 Software Design`, and add the people to it.
3. **Timetable**: add a class time for today that starts now and lasts 5 minutes, in the camera's
   room (**Camera › Room**). The class starts by itself within seconds (a class time already under
   way starts at once). **Import** loads the school's courses and class times from EduPage.
4. **Live**: the running class, with your name on your face; anyone not in the course (the
   professors) shows as *Unknown*. Each person turns *Present* the first time the camera
   recognises them; a teammate who walks in later turns *Present* when they appear.
5. **Classes**: the class page lists who was present and when they were first seen, manual
   corrections (e.g. *Excused* for someone the camera missed) and **CSV** export.

## How it works

| Step | What happens | Where |
|---|---|---|
| Detect | SCRFD-10G finds faces and 5 landmarks in each frame | `vision/faces.py` |
| Align + embed | landmarks → upright 112×112 face → ArcFace R50 → 512-d vector | `vision/faces.py` |
| Match | cosine similarity to each saved person's face samples, one face per person, threshold 0.40 | `vision/gallery.py` |
| Track | faces followed between frames; a name is a vote over the last recognitions | `vision/tracker.py` |
| Live view | names on recognised people, *Person N* (blue) on saved but unnamed ones, *Unknown* on everyone else | `vision/overlay.py`, `vision/live.py` |
| Timetable | weekly class times start and end each class by themselves, in the camera's room | `backend/service.py` |
| Import | courses and class times from the school's EduPage timetable (e.g. newuu.edupage.org); classes that overlap in the same room are discarded and listed | `backend/edupage.py` |
| Attendance | recognised at least once during the class → present (first sighting kept); others absent | `backend/service.py`, `backend/attendance.py` |
| API + dashboard | FastAPI + SQLite, plain HTML/JS | `backend/api.py`, `web/` |

The models run on ONNX Runtime with CoreML (Apple GPU), about 35 ms per frame for detection.
Only people in the running class's course can be recognised during a class.

## Settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `CLASSVISION_CAMERA` | `0` | camera on first start (afterwards set on the Camera page) |
| `CLASSVISION_THRESHOLD` | `0.40` | similarity needed to accept a match |
| `CLASSVISION_DET_SIZE` | `640` | detector input size; `960` or `1280` finds smaller, farther faces |
| `CLASSVISION_PORT` | `8000` | web port |
| `CLASSVISION_PROVIDER` | | `cpu` to disable CoreML |
| `CLASSVISION_BLUR` | `0` | `1` pixelates everyone who is not recognised (privacy mode) |

## Tests

```bash
uv run pytest
```

## Notes

- Face models: InsightFace `buffalo_l` (SCRFD-10G, ArcFace R50 / WebFace600K), licensed for
  non-commercial research use.
- Data lives in `data/classvision.db` on this Mac only (not in git): names, face embeddings and
  small face pictures. Deleting a person deletes all of it. Only use it with people who agreed to
  take part, and turn *Save new faces* off before showing it to others (e.g. at a
  defense), or their faces are saved too.
