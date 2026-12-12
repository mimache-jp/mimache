// デプロイの前に、config/public.json の値を wrangler.toml に書き込む（設定の元は config/public.json だけ）
import fs from "node:fs";

const c = JSON.parse(fs.readFileSync(new URL("../config/public.json", import.meta.url), "utf8"));
const path = new URL("./wrangler.toml", import.meta.url);
const before = fs.readFileSync(path, "utf8");
const after = before
  .replace(/^name = ".*"$/m, `name = "${c.worker_name}"`)
  .replace(/^database_name = ".*"$/m, `database_name = "${c.d1_name}"`)
  .replace(/^database_id = ".*"$/m, `database_id = "${c.d1_id}"`);
fs.writeFileSync(path, after);
console.log(before === after ? "wrangler.toml: config/public.json と同じ" : "wrangler.toml: config/public.json の値に更新");
