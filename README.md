# Traffic Violation Monitor

Flask runs vehicle detection and tracking on uploaded video, a browser webcam or USB camera, or a configured RTSP feed. Calibrate the camera in the dashboard, start a run, and review its recorded events and annotated still images.

| Rule | Calibration |
| --- | --- |
| Red-light crossing | Mark the stop line, the travel direction, and the corresponding traffic signal. The signal classifier expects the red lamp near the top of the box. |
| Speeding | Enable speeding. Mark two lines across the same lane, in entry-to-exit order. Enter their measured distance along the road in metres and the speed limit in km/h. |
| Restricted zone | Enable the zone check and draw a box over the restricted area. The app records a vehicle when the bottom centre of its bounding box is observed inside the box. |

Speed estimates depend on the measured distance, video timestamps, camera position and tracking quality. Use a fixed view, test each calibration with known traffic and review the evidence before drawing conclusions. RTSP timing is based on frame receipt and can vary with buffering or network conditions.

## Run locally

Use Python 3.12. These commands are for Windows PowerShell.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe fetch_model.py
.\.venv\Scripts\python.exe app.py
```

Open [the local dashboard](http://127.0.0.1:5000). Use **Upload video** to choose a clip, or place authorized clips in `dataset/videos/` to add them to the source list. Use **Browser camera** and grant camera access when prompted. The camera stays in preview while you calibrate it.

For an IP camera, set `CAMERA_RTSP_URL` in the backend environment before launch, then choose **Configured IP camera**. The Flask host must be able to reach the camera. Keep any RTSP credentials in the environment.

Local runs and evidence use `data/monitor.sqlite3` by default. The original videos stay in your sample folder. Uploaded copies are removed when their run finishes or is stopped. A completed run remains visible in the history and can be repeated by loading the source again.

## Deploy with Railway, Vercel and TiDB Cloud

The same GitHub repository supplies both deployments. Flask receives video uploads and frames directly. It starts a background processing thread for uploaded video and RTSP. Browser-camera frames trigger processing as they arrive. Vercel serves the dashboard, and TiDB stores run metadata and evidence snapshots.

1. **TiDB Cloud.** Create a database and a user with permission to create and use the two monitor tables. Copy the endpoint details from the Connect panel. Use the exact username shown there, including any prefix. [TiDB Cloud's PyMySQL connection guide](https://docs.pingcap.com/tidbcloud/dev-guide-sample-application-python-pymysql/)
2. **Vercel.** Import the GitHub repository, choose `frontend` as the Root Directory, and reserve the production domain for the dashboard. The first build requires `TRAFFIC_API_BASE`, so set it after the Railway HTTPS domain is available.
3. **Railway.** Import the same repository and deploy from the repo root. The Docker build installs the verified OpenCV Zoo model. Keep one replica. Set the variables below, then generate a public HTTPS domain under Networking. [Railway's Flask deployment guide](https://railway.com/guides/flask)
4. **Connect the services.** Set Vercel's `TRAFFIC_API_BASE` to the Railway HTTPS origin and deploy again. Open the Vercel URL and enter the monitor access key through **Set access key**. Upload a short video and verify the completed run appears in history. The app relies on browser HTTPS for hosted camera access.

| Railway variable | Value |
| --- | --- |
| `DATABASE_URL` | `mysql+pymysql://USER:PASSWORD@HOST:PORT/DATABASE`. Percent-encode reserved characters in the username and password. The app creates the tables and verifies the TLS certificate and hostname. |
| `FRONTEND_ORIGIN` | Exact Vercel production origin, for example `https://your-project.vercel.app`. |
| `TRAFFIC_ACCESS_KEY` | A private random value of at least 24 characters. Keep it in Railway and share it only with demo operators. |
| `CAMERA_RTSP_URL` | Optional private RTSP URL. Use local Flask for a camera on your local network unless your Railway service has a route to the camera. |
| `DATABASE_CA_FILE` | Optional CA bundle path if your TiDB endpoint requires a custom CA. |
| `MAX_UPLOAD_MB` | Optional. The default hosted upload limit is 100 MiB, including multipart form overhead. |

The hosted configuration is for a single operator workflow. An interrupted container marks the run as interrupted when it starts back up. The database preserves prior events. The application repository carries no project-level license. The detector uses the Apache-2.0 OpenCV Zoo YOLOX model, and the tracker uses the MIT-licensed Supervision package. See [third-party component details](third-party/README.md).

## Run the rule tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
