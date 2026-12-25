# Deploy from GitHub to the DECSI server

Every push to `main` runs the tests on GitHub. With this set up, a push that passes
the tests is then deployed to the DECSI server automatically:

1. GitHub runs the tests and builds the image (jobs `test` and `docker`).
2. If both pass, the `deploy` job runs **on the DECSI server**, through a GitHub
   Actions *self-hosted runner* installed there.
3. The runner runs `scripts/deploy_server.sh`, which:
   - refuses to start if files tracked by git were edited by hand on the server;
   - updates the code to the pushed commit (fast-forward only);
   - takes a backup of the database and uploads (`run_backup.sh`);
   - rebuilds and restarts the stack (`docker compose -f docker-compose.prod.yml up -d --build`);
   - applies the database migrations;
   - waits until the web service reports healthy, and fails the job if it does not.

The runner connects **out** to github.com over HTTPS. The server needs no inbound
access from the internet, no open ports and no SSH key stored at GitHub.

Pull requests never deploy. Only pushes to `main` do.

## What stays the same on the server

- `.env`, the TLS certificates and the `backups/` folder are not touched.
- The database volume is only changed by the migrations of the new version.
- The steps are the same as a manual update (deploy/PRODUCTION.md), plus the backup.

## One-time setup

### 1. Check the server

On the server, as `administrator`, in `/home/administrator/Documents/decsi_loan`:

```bash
git status            # should show no modified files
git pull              # gets scripts/deploy_server.sh
docker ps             # works without sudo
curl -sI https://github.com | head -1    # outbound HTTPS works
```

If `docker ps` needs sudo, add the user to the docker group
(`sudo usermod -aG docker administrator`), then log out and in again.

If `git pull` asks for a password, set up a read-only **deploy key** for the
repository (GitHub → repository Settings → Deploy keys) and use the SSH remote.

### 2. Install the runner

1. On GitHub open **habenkiros/decsi_loan → Settings → Actions → Runners →
   New self-hosted runner**, choose **Linux** and **x64**.
2. On the server, run the commands GitHub shows, in a folder of its own (not in
   the project folder), for example `~/actions-runner`.
3. When `./config.sh` asks:
   - runner group: press Enter (Default);
   - runner name: `decsi-prod`;
   - **additional labels: `decsi`** (the deploy job only runs on a runner with this label);
   - work folder: press Enter.
4. Install it as a service so it starts after a reboot:

   ```bash
   sudo ./svc.sh install administrator
   sudo ./svc.sh start
   sudo ./svc.sh status
   ```

The runner should now show as **Idle** on the Runners page.

### 3. Add the production environment

**Settings → Environments → New environment**, name it `production`.

- Optional but recommended: tick **Required reviewers** and add the people who may
  approve a release. Each deploy then waits for one of them to click **Approve**
  in the Actions tab, so nothing reaches DECSI without someone deciding it.
- Under **Deployment branches**, choose **Selected branches** and add `main`.

### 4. Turn deploys on

**Settings → Secrets and variables → Actions → Variables → New repository variable**:

| Name | Value |
|---|---|
| `DEPLOY_ENABLED` | `true` |
| `DECSI_DEPLOY_DIR` | only if the project is not in `/home/administrator/Documents/decsi_loan` |

Until `DEPLOY_ENABLED` is `true` the deploy job is skipped, so pushes never sit
waiting for a runner that is not there yet.

### 5. First deploy

Push a commit to `main` (or re-run the latest workflow run). In the **Actions** tab
the run shows `test`, `docker`, then `deploy`. The deploy log ends with
`Deployed <commit>: web is healthy`.

## Day to day

- Push to `main`. The deploy follows automatically if the tests pass, after
  approval if you set up reviewers.
- A failed test means no deploy. The server keeps running the previous version.
- To pause deploys, set `DEPLOY_ENABLED` to `false`, or stop the runner
  (`sudo ./svc.sh stop` in `~/actions-runner`).
- To deploy by hand on the server: `scripts/deploy_server.sh` (newest `main`) or
  `scripts/deploy_server.sh <commit>`.
- The last deployed commit is written to `.last_deployed` in the project folder.

## When a deploy fails

The job log says which step failed.

- **"Files tracked by git were edited on the server"**: someone changed code on the
  server. Run `git status` and `git diff`, move the change into the repository, then
  `git stash` (or `git checkout -- <file>`) on the server and re-run the job.
- **"Backup failed"**: nothing was changed. Check disk space and the backup log.
- **"web is 'unhealthy'"**: the new version started but does not answer. The log
  shows the last web output and the command to go back to the previous version:

  ```bash
  APP_VERSION=<previous commit> docker compose -f docker-compose.prod.yml up -d --no-build web ops-tick
  ```

  If the update changed the database, also restore the backup taken just before it
  (deploy/backup/README.md).

## Security notes

- The repository is private. Do not make it public while the runner is installed:
  a self-hosted runner on a public repository can be used by anyone's pull request.
- The runner runs as `administrator`, which can control Docker. Only people with
  write access to the repository can push to `main`; keep that list short, and use
  branch protection on `main` if more people get access.
- No DECSI passwords or keys are stored at GitHub. The server's `.env` stays on the
  server.
