# Put the app online (free, on Render)

You will end up with a web address like `https://figma-elementor-agent.onrender.com` where you
paste a Figma link and get a website preview plus an Elementor ZIP.

You need: a GitHub account, a Render account and a Figma account. All three have free plans.

---

## Part 1: Put the code on GitHub

1. Unzip the project ZIP on your computer.
2. Go to https://github.com and sign in (or sign up).
3. Click **+** (top right) → **New repository**.
4. Name it `figma-elementor-agent`. Choose **Private**. Click **Create repository**.
5. On the next page, click the link **uploading an existing file**.
6. Open the unzipped `figma-elementor-agent` folder on your computer, select **everything inside it**
   (the `backend` folder, `tests`, `README.md`, `render.yaml`, `requirements.txt`, and the rest),
   and drag it all into the GitHub page.
   - Upload the *contents* of the folder, not the folder itself. `render.yaml` and `requirements.txt`
     must be at the top level of the repository.
   - Do **not** upload a `.venv` folder if you have one. It is large and not needed.
7. Wait until the files are listed, then click **Commit changes**.

## Part 2: Create the website on Render

1. Go to https://render.com and sign up with **GitHub** (easiest). Allow Render to see your repository.
2. Click **New** → **Web Service** → pick the `figma-elementor-agent` repository.
3. Fill in:
   - **Language / Runtime:** Python 3
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:**
     `uvicorn backend.api.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips "*"`
   - **Instance type:** Free
4. Under **Environment Variables**, add:

   | Key | Value |
   |---|---|
   | `F2E_API_KEY` | a long secret of your own, e.g. 30+ random letters and numbers. This is your **app key**. |
   | `F2E_PREVIEW_DIR` | `/tmp/previews` |
   | `F2E_PREVIEW_TTL` | `86400` (previews last 24 hours) |
   | `FIGMA_TOKEN` | optional: your Figma personal access token. Then nobody pastes a token in the app; it can read every file your Figma account can open. Keep it secret like the app key. |

   Not needed if you only use **Convert .fig file** (upload). Render's free plan has 512 MB of memory: very large
   .fig files (over about 150 MB) may be slow or stop with an out-of-memory error there; a paid instance fixes that.

5. Click **Create Web Service**. The first build takes a few minutes. When the log says
   `Application startup complete`, open the address shown at the top (`https://….onrender.com`).

You should see the **Figma → Elementor Agent** dashboard with a green "Server online" dot.

> Alternative: **New → Blueprint** reads `render.yaml` and fills all of this in for you, including a
> random app key. You can then see the key under the service's **Environment** tab.

## Part 3: Get a Figma token

1. In Figma: click your profile picture → **Settings** → **Security** → **Personal access tokens** →
   **Generate new token**.
2. Give it a name, and set **File content** to **Read-only**. Copy the token (it starts with `figd_`).
   Figma shows it only once.

## Part 4: Use it

1. Open your Render address.
2. Paste your **app key** (the `F2E_API_KEY` value).
3. Paste a **Figma link**:
   - the whole file → every frame on the file's first page becomes a page of the website, or
   - right-click one frame → **Copy link to selection** → only that frame is imported.
4. Paste your **Figma token** and click **Convert to website**.
5. Switch between Desktop / Tablet / Mobile, open pages, read the notes, and click
   **Download Elementor ZIP** when you're happy.

## Part 5: Put the page into WordPress

You need a WordPress site with the free **Elementor** plugin (Plugins → Add New → search "Elementor" →
Install → Activate).

1. Unzip the Elementor ZIP on your computer.
2. WordPress dashboard → **Templates → Saved Templates → Import Templates** → choose the file in the
   `templates` folder. Elementor copies the images into your Media Library by itself; do this soon after
   downloading, because a sleeping free server forgets its files.
3. **Pages → Add New** → **Edit with Elementor** → folder icon → **My Templates** → **Insert** → **Publish**.

4. **If your design has a form:** the ZIP also contains `figma-elementor-forms.zip`. Install it once:
   **Plugins → Add New Plugin → Upload Plugin** → choose `figma-elementor-forms.zip` → **Install Now** →
   **Activate**. Form messages are then e-mailed to your administration e-mail (change it under
   **Settings → General → Form submissions e-mail**). Send one test message from the published page; if it
   does not arrive, your host blocks PHP e-mail, so install an SMTP plugin such as "WP Mail SMTP".

If an image shows as a grey placeholder, convert again, download a fresh ZIP and import again.

The first visit after a quiet period can take up to about a minute, because free Render servers go to
sleep when unused and have to wake up.

## Updating the app later

Upload the changed files to the same GitHub repository (Add file → Upload files → Commit).
Render rebuilds automatically.

## Good to know

- **Previews are temporary.** On the free plan, files are wiped whenever the server restarts or
  sleeps, so download the ZIP when you need it. Paid disks or S3 storage can come later.
- **Your Figma token** is sent to your server for one import and is not saved there. "Remember in this
  browser" stores it only in your own browser.
- **Best results:** build your Figma frames with **Auto Layout**. Frames without it are stacked by
  position, and the dashboard tells you which ones.
- **Tested on real Elementor:** the ZIP is checked by importing it into WordPress + Elementor 4.5 (see
  `tests/wordpress`). Still look over each page once before publishing.
