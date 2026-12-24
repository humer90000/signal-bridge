// runs a .pine file in pinets (open source pine runtime). it is not TradingView, but it
// catches logic mistakes. jobs come in on stdin, results go out on stdout
import { PineTS } from "pinets";
import fs from "node:fs";

const jobs = JSON.parse(fs.readFileSync(0, "utf8"));
const out = [];

for (const job of jobs) {
  let source = fs.readFileSync(job.script, "utf8");
  for (const [from, to] of job.replace || []) {
    if (!source.includes(from)) throw new Error("nothing to replace: " + from);
    source = source.replace(from, to);
  }
  const pine = new PineTS(job.bars, "TEST", "D");
  pine.setAlertMode("all");      // by default history does not fire alerts
  const ctx = await pine.run(source);

  const marked = (name) =>
    (ctx.plots[name]?.data || []).map((p, i) => (p.value ? i : -1)).filter((i) => i >= 0);

  out.push({
    buy: marked("Buy"),
    sell: marked("Sell"),
    rsiBull: marked("RSI only (bull)"),
    obvBull: marked("OBV only (bull)"),
    rsiBear: marked("RSI only (bear)"),
    obvBear: marked("OBV only (bear)"),
    alerts: (ctx.alerts || []).filter((a) => a.type === "alert").map((a) => ({ bar: a.bar_index, text: a.message })),
  });
}
process.stdout.write(JSON.stringify(out));
