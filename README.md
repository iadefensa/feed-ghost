# IA Defensa Feed Ghost

A dual-purpose feed neutralization tool for browsing RSS/Atom feeds and accessing their entries via the [Internet Archive](https://web.archive.org/), to avoid visiting or subscribing to sites that may excessively track you or otherwise not match your values.

1. [**Interactive feed viewer:**](https://iadefensa.github.io/feed-ghost/) A tool where you enter any feed URL and browse its entries, with each item linked to `web.archive.org` instead of the original site.
2. **Automated feed neutralization service:** Fork this repo, configure feeds to follow, and a daily GitHub Action fetches them, rewrites all item links to `web.archive.org`, and publishes the modified feeds to your own GitHub Pages site so that you can follow the neutralized feeds in your feed reader.

## 1. Using the Interactive Feed Viewer

Visit [Feed Ghost](https://iadefensa.github.io/feed-ghost/) and paste any RSS or Atom feed URL into the input field. The tool will:

1. fetch the feed (falling back to CORS proxies if needed),
2. display the entries with their titles and dates (at most 10 when falling back to rss2json),
3. link each entry to `https://web.archive.org/web/[original URL]`, and
4. provide a secondary _Save to archive_ link (`https://web.archive.org/save/[original URL]`) to trigger archiving of pages not yet captured.

No data is stored or transmitted beyond what’s necessary to fetch and display the feed.

## 2. Setting Up Your Own Automated Feed Neutralization Service

**Privacy note:** GitHub Pages is free only for public repositories. If your fork is public, your config.json and the list of feeds you follow will be publicly visible. Keep this in mind before adding feeds you’d prefer not to disclose.

### a. Fork This Repository

Click _Fork_ on the GitHub repository page. All subsequent steps happen in your fork.

### b. Create and Edit config.json

Copy config.example.json to config.json and replace the example entry with your feeds:

```json
{
  "feeds": [
    {
      "url": "https://example.com/rss.xml",
      "name": "Example Blog"
    },
    {
      "url": "https://example.net/feed"
    }
  ]
}
```

Once done, commit the changes to your fork.

Working with a copy allows you to work on your fork and still pull updates from [the original repository](https://github.com/iadefensa/feed-ghost/).

**Fields:**

| Field | Required | Description |
| --- | --- | --- |
| `url` | Yes | Full URL to an RSS 2.0 or Atom feed |
| `name` | No | Display name for the feed. Falls back to the feed’s `<title>` if omitted |

**Changing the schedule:**

The workflow runs daily by default and it’s recommended to keep the schedule light. To change it, edit the `cron:` line in .github/workflows/feeds.yml. (Tools like [crontab.guru](https://crontab.guru/) can help build a custom expression.)

### c. Enable GitHub Pages

1. Go to your fork’s _Settings_ → _Pages_. (If Actions are disabled in your fork, enable them first under
_Actions_ → _Enable_.)
2. Under _Source_, select _Deploy from a branch_.
3. Choose branch: `main`, folder: `/ (root)`.
4. Click _Save_.

Your feeds will be available at `https://[your-username].github.io/feed-ghost/feeds/`.

### d. Run the Action for the First Time

The workflow runs automatically each day, but you can trigger it immediately:

1. Go to _Actions_ → _Update feeds_
2. Click _Run workflow_ → _Run workflow_

The workflow will fetch your configured feeds, rewrite their item links, and commit the results to the “feeds” directory as well as a generate-feeds.log summary to your repository. GitHub Pages will then redeploy automatically.

### e. Locating Your Feeds

After the workflow runs:

* `https://[your-username].github.io/feed-ghost/feeds/`—index of all feeds
* `https://[your-username].github.io/feed-ghost/feeds/[slug].xml`—individual feeds, where `[slug]` is derived from the feed URL

The feed files are valid RSS/Atom XML with item links rewritten to `https://web.archive.org/web/[original URL]`. You can subscribe to the feeds in any feed reader.

## Notes

* **Feed format support:** RSS 2.0 and Atom are supported. Older RSS 0.9x variants may work, but other formats (RSS 1.0, JSON Feed) do not.
* **Archive availability:** Not all URLs may have an archived copy on `web.archive.org`. The _Save to archive_ link and prefixed links will open whatever the Internet Archive has—or its “Save Page Now” interface if nothing is captured yet.
* **CORS:** Most feed servers do not send CORS headers, so when a direct fetch fails, the viewer automatically retries via [AllOrigins](https://allorigins.win/), then, if that fails too, via [rss2json](https://rss2json.com/). Each proxy used receives the feed URL along with your request’s metadata, including your IP address and browser details.
* **Private feeds:** Feeds behind authentication are not supported.

## Working on Feed Ghost

Note: This section assumes working with dependencies installed (`pip install -r requirements.txt`).

### Tests

```shell
python3 -m unittest discover -s test
```

Runs test/test_generate_feeds.py, which covers generate-feeds.py without network access: feed processing and link rewriting, fetching with the browser user-agent retry and the Internet Archive fallback (retries, backoff, request spacing), and full runs of the script from a temporary copy (output files, log, cached and stale feeds).