# CI/CD

GitHub never SSHs into your Pi. The Pi runs a small agent (self-hosted runner) that **pulls** jobs. That works on any home Wi-Fi, no public IP.

```
you  --pull request merged into main-->  your private copy (GitHub)
                    |
                    | job waiting for a runner labeled "raspi"
                    v
              your Pi (runner already connected)
                    |
                    v
         run the tests, sync repo to DEPLOY_DIR, apps install/up
```

Each person deploys from **their own private copy** to **their own Pi**. Do not add a runner on the upstream repo ([spaguetti-nomad-pi/spaguetti-nomad-pi](https://github.com/spaguetti-nomad-pi/spaguetti-nomad-pi)).

The workflow is skipped on upstream and runs on any other copy. Defaults work with no edits (`DEPLOY_DIR=$HOME/spaguetti-nomad-pi`).

## Why private, and not a fork

A fork of a public repo is public, and GitHub does not let you make it private. A runner on a public repo is a bad idea twice over:

- **Deploy logs are public.** They show your hostname, your paths, and whatever the apps print while installing.
- **Anyone can open a pull request.** A pull request can bring its own workflow, and that workflow can ask for your runner. The runner has `sudo` on your Pi.

A private repo has neither problem: only you read the logs, only you push. GitHub gives the same advice for self-hosted runners.

Keep a public fork only to send pull requests upstream. Never register a runner on it.

## 1. Create your private copy

On GitHub, create a new **private** repo. Leave it empty (no README, no license). Then, on your computer:

```bash
git clone https://github.com/spaguetti-nomad-pi/spaguetti-nomad-pi.git
cd spaguetti-nomad-pi
git remote rename origin upstream
git remote add origin git@github.com:<you>/<your-private-repo>.git
git push -u origin main
```

That push queues the first deploy. It waits for the runner from step 4 and then stops on its own: the commit did not come from a pull request. Step 5 runs the first deploy by hand.

## 2. Get a registration token

On **your private copy** (not upstream):

1. **Settings → Actions → Runners → New self-hosted runner**.
2. Choose Linux. Copy the **registration token** (not the commands). You will paste it on the Pi in step 4.

## 3. `cicd/deploy.env` (on the Pi)

This file stays on the Pi (gitignored). GitHub never reads it. It tells the runner **which repo** to listen to and **where** to put the code on disk.

SSH into the Pi. The clone that `setup.sh` made is enough; the Pi never needs credentials for your private repo.

```bash
cd ~/spaguetti-nomad-pi
cp cicd/deploy.env.example cicd/deploy.env
```

Set `REPO_URL` to your private copy:

```bash
# cicd/deploy.env
DEPLOY_DIR=$HOME/spaguetti-nomad-pi
REPO_URL=https://github.com/<you>/<your-private-repo>
RUNNER_LABEL=raspi             # must match the workflows in .github/workflows/
```

Do not put SSH host, user, or passwords here. The Pi already has the code; the runner just updates that folder.

## 4. Register the runner (once, on the Pi)

```bash
./cicd/install-runner.sh <token>
```

The script refuses to run if `REPO_URL` is the upstream repo.

In GitHub, **Settings → Actions → Runners**, the runner should show **Idle**.

## 5. Deploy

The first time, start it by hand: **Actions → Deploy → Run workflow**, on `main`. The Pi must be on and online. After that, every pull request merged into `main` deploys.

The deploy first runs the tests on the Pi, from the code it just fetched. If one fails, it stops there and the Pi keeps the version it had. A merge that only changes docs (`*.md`, `docs/`) is not deployed at all; a run started by hand always is.

The deploy **mirrors** the repo into `DEPLOY_DIR`. Anything in that folder that is not in the repo is deleted, hand edits included. Only the gitignored `.env` files are kept. Do not leave notes or local changes there.

## 6. Branches

`main` is what runs on the Pi. Nothing is pushed to it directly.

```
your branch  --PR-->  develop  --PR-->  main  -->  deploy
```

1. Create `develop` from `main` and make it the default branch (**Settings → General**), so new branches and pull requests start there.
2. Work on a short branch cut from `develop` and open a pull request back to it. The checks run on your Pi's runner, so they use no Actions minutes. Merge when they pass. Nothing is deployed.
3. When `develop` is ready for the Pi, open a pull request from `develop` to `main`. This time the checks run on a GitHub-hosted runner, a second machine with a clean install. Merge it with a merge commit, not a squash: `main` and `develop` keep the same history. That merge deploys.
4. An urgent fix goes on a branch cut from `main`, with a pull request to `main` and then one from `main` back to `develop`.

A free GitHub plan cannot protect a branch of a private repo, so two brakes stand in for that:

- **On your computer**, a hook stops a push to `main` or `develop`. Turn it on once per clone:

  ```bash
  git config core.hooksPath .githooks
  ```

- **On the Pi**, the deploy job first asks GitHub whether the commit came from a pull request merged into `main`. If it did not, nothing is deployed. A run started by hand skips the question; that is how the first deploy and a re-deploy work.

Pull new code from upstream the same way, through a pull request:

```bash
git fetch upstream
git switch -c update-from-upstream origin/develop
git merge upstream/main
git push -u origin HEAD
gh pr create --base develop
```

## Moving the runner to another repo

A runner belongs to one repo. To point the Pi at a different one, unregister it first:

```bash
cd ~/actions-runner
sudo ./svc.sh stop
sudo ./svc.sh uninstall
./config.sh remove --token <removal-token>
```

The removal token is on the old repo: **Settings → Actions → Runners →** the runner **→ Remove**. Then change `REPO_URL` and repeat steps 2 to 4.
