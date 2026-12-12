const REPOSITORY = "johnkarii474-lgtm/automated-podcast";
const BRANCH = "main";
const CRON_EXPRESSION = "5,15,25,35,45,55 * * * *";

const PUBLISHERS_BY_UTC_MINUTE = Object.freeze({
  5: { name: "ABC News", workflow: "acast-video-publisher.yml" },
  15: { name: "CBS News", workflow: "cbs-acast.yml" },
  25: { name: "Fox News", workflow: "fox-acast.yml" },
  35: { name: "ABC News", workflow: "acast-video-publisher.yml" },
  45: { name: "CBS News", workflow: "cbs-acast.yml" },
  55: { name: "Fox News", workflow: "fox-acast.yml" },
});

const GITHUB_API_VERSION = "2026-03-10";
const MAX_ATTEMPTS = 3;

function sleep(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

async function triggerPublisher(publisher, env, scheduledAt) {
  const token = env.GITHUB_TOKEN?.trim();
  if (!token) {
    throw new Error(
      "Missing GITHUB_TOKEN secret. Add it to the Cloudflare Worker before enabling scheduled publishing.",
    );
  }

  const url = `https://api.github.com/repos/${REPOSITORY}/actions/workflows/${publisher.workflow}/dispatches`;
  const payload = {
    ref: BRANCH,
    // CBS and Fox default to dry-run mode for manual dispatches.
    // Explicitly pass false so all external triggers publish live.
    inputs: { dry_run: "false" },
  };

  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
    let response;
    try {
      response = await fetch(url, {
        method: "POST",
        headers: {
          Accept: "application/vnd.github+json",
          Authorization: `Bearer ${token}`,
          "Content-Type": "application/json",
          "User-Agent": "acast-podcast-cloudflare-scheduler",
          "X-GitHub-Api-Version": GITHUB_API_VERSION,
        },
        body: JSON.stringify(payload),
      });
    } catch (error) {
      if (attempt === MAX_ATTEMPTS) {
        throw new Error(
          `Network error dispatching ${publisher.name}: ${error instanceof Error ? error.message : String(error)}`,
        );
      }
      await sleep(attempt * 1500);
      continue;
    }

    if (response.ok) {
      const responseText = await response.text();
      let result = null;
      if (responseText) {
        try {
          result = JSON.parse(responseText);
        } catch {
          result = null;
        }
      }
      console.log(
        JSON.stringify({
          event: "publisher_dispatched",
          publisher: publisher.name,
          workflow: publisher.workflow,
          scheduled_at: scheduledAt.toISOString(),
          status: response.status,
          run_id: result?.workflow_run_id ?? null,
          run_url: result?.run_url ?? null,
        }),
      );
      return;
    }

    const responseText = (await response.text()).slice(0, 500);
    const retryable = response.status === 429 || response.status >= 500;
    if (!retryable || attempt === MAX_ATTEMPTS) {
      throw new Error(
        `GitHub rejected the ${publisher.name} dispatch (HTTP ${response.status}): ${responseText}`,
      );
    }

    const retryAfterSeconds = Number(response.headers.get("retry-after"));
    const delay = Number.isFinite(retryAfterSeconds) && retryAfterSeconds > 0
      ? Math.min(retryAfterSeconds * 1000, 10000)
      : attempt * 2000;
    console.warn(
      `${publisher.name} dispatch received HTTP ${response.status}; retrying in ${delay} ms (attempt ${attempt + 1}/${MAX_ATTEMPTS}).`,
    );
    await sleep(delay);
  }
}

export default {
  async fetch(request) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/health") {
      return new Response(
        JSON.stringify({
          status: "ok",
          service: "acast-podcast-scheduler",
          timezone: "UTC (minute marks match Kenya time)",
          cron: CRON_EXPRESSION,
          publishers: ["ABC News", "CBS News", "Fox News"],
        }, null, 2),
        {
          status: 200,
          headers: { "Content-Type": "application/json; charset=utf-8" },
        },
      );
    }
    return new Response("Not found", { status: 404 });
  },

  async scheduled(controller, env, ctx) {
    const scheduledAt = new Date(controller.scheduledTime);
    const publisher = PUBLISHERS_BY_UTC_MINUTE[scheduledAt.getUTCMinutes()];

    if (!publisher) {
      console.warn(
        `Ignoring unexpected scheduled minute ${scheduledAt.getUTCMinutes()} for cron ${controller.cron ?? "unknown"}.`,
      );
      return;
    }

    console.log(
      JSON.stringify({
        event: "scheduler_tick",
        publisher: publisher.name,
        cron: controller.cron ?? CRON_EXPRESSION,
        scheduled_at: scheduledAt.toISOString(),
      }),
    );

    ctx.waitUntil(triggerPublisher(publisher, env, scheduledAt));
  },
};
