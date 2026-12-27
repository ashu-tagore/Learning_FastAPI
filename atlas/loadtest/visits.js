// Plays visitors of Atlas, arriving at a steady rate (lesson 7.12):
//
//   docker compose --profile app up -d
//   docker compose --profile app run --rm --no-deps -e RATE=20 loadtest
//
// JavaScript, because k6 scripts are written in it. The program that runs them isn't, which
// is why one core is enough to keep a whole Atlas busy.
import http from "k6/http";
import { check } from "k6";

const ATLAS = "http://127.0.0.1:8000";
// Keyword search by default: with "hybrid" this measures the embedding model instead.
const SEARCH_MODE = __ENV.SEARCH_MODE || "keyword";
const WORDS = ["metric", "handler", "checkpoint", "engine", "event", "early", "stopping",
  "distributed", "logger", "accuracy", "loss", "trainer", "validation", "scheduler"];

export const options = {
  scenarios: {
    visits: {
      // New visitors arrive whether or not Atlas has answered the earlier ones, like real
      // people. A fixed number of users who wait for each answer would slow down with Atlas
      // and hide how bad it gets.
      executor: "constant-arrival-rate",
      rate: Number(__ENV.RATE || 10),
      timeUnit: "1s",
      duration: __ENV.DURATION || "20s",
      preAllocatedVUs: 500,
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.01"],
    dropped_iterations: ["count==0"],
    "http_req_duration{name:issues}": ["p(95)<300"],
    "http_req_duration{name:issue}": ["p(95)<300"],
    "http_req_duration{name:search}": ["p(95)<300"],
  },
  summaryTrendStats: ["med", "p(95)", "p(99)", "max"],
};

// One visit: look at the open issues, read one, search the code for something in it.
export default function () {
  const issues = get("issues", "/issues");
  // Checked before parsing: an overloaded server's answer may not be JSON.
  const items = issues.status === 200 ? issues.json("items") : [];
  if (items.length > 0) {
    get("issue", `/issues/${pick(items).id}`);
  }
  get("search", `/search?q=${pick(WORDS)}%20${pick(WORDS)}&mode=${SEARCH_MODE}`);
}

function get(name, path) {
  // The tag groups all issues under one name instead of one name for each number.
  const response = http.get(ATLAS + path, { tags: { name } });
  // By status: a refused request is fast, and would make the numbers look wonderful.
  check(response, { "status is 200": (r) => r.status === 200 });
  return response;
}

function pick(list) {
  return list[Math.floor(Math.random() * list.length)];
}
