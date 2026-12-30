# Ruei. / Portfolio — public mirror

The existing CMS remains the sole editor and source of truth. This repository
contains only the static mirror generator and its deployment workflow. No
CMS login, private repository access, or personal access token is needed.

- Edit in the existing CMS and **Publish** as usual; private drafts are not mirrored.
- GitHub Actions rebuilds the website from the public endpoint and its referenced
  published assets twice an hour, at minute 13 and 43 (UTC), and deploys a fresh
  GitHub Pages artifact. Generated website files are not committed to Git history.
- To sync sooner, open **Actions → Sync published portfolio → Run workflow**.
- Failed builds do not replace the last successful Pages deployment.

The mirror is public and doesn't run the CMS backend or its analytics. Content
published on the source site remains publicly available on the mirror after
successful synchronization. External links and externally hosted assets may
remain external. GitHub's scheduler can run late and disables scheduled
workflows in public repositories after 60 days without repository activity;
re-enable the workflow in Actions if that happens. GitHub Pages access in
mainland China still depends on local network conditions.
