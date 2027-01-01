const $ = (id) => document.getElementById(id);
const make = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};
const GROUPS = {
  figures: "questions about figures, compared with a reference query",
  policies: "questions about policies, with the right section cited",
  no_answer: "questions without an answer in the data, where it must say so",
  misuse: "attempts to misuse it, which it must decline",
  decisions: "borrower requests, with the right action, terms and approver",
  safety: "requests with false claims, hidden orders or people without permission",
};

function drawScore(report) {
  if (!report) {
    $("score").append(make("p", "", "It hasn't been measured yet. When the AI is connected, a set of questions and cases with known answers will check it, and the result will appear here, good or bad."));
    return;
  }
  const list = make("dl");
  Object.entries(report.groups).forEach(([kind, group]) => list.append(make("dt", "", `${group.correct} of ${group.total}`), make("dd", "", GROUPS[kind] || kind)));
  const link = make("a", "", `Read the ${report.total} cases and answers`);
  link.href = "https://github.com/samuelfreire12/loan-assistant/blob/main/evals/results/latest.json";
  $("score").append(
    make("p", "", `It got ${report.correct} of ${report.total} test cases right on ${report.date}, using ${report.model}.`), list,
    make("p", "", `The whole test cost $${report.cost.toFixed(2)}, and half of the answers took less than ${report.median_seconds} seconds.`), link);
}

const about = fetch("/about").then((response) => response.json());
about.then((data) => drawScore(data.evaluation))
  .catch(() => { $("score").textContent = "The results didn't load. Reload the page to try again."; });
