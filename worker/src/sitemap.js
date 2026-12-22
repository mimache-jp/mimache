// /sitemap.xml：固定のページと、速報アーカイブ（D1 の archive_pages）の事案ページ。検索エンジンに新しい事案のページを早く見つけてもらう
import { config } from "./config.js";

const FIXED = [["/", "daily", "1.0"], ["/incidents/", "hourly", "0.9"], ["/plan", "monthly", "0.6"], ["/legal/terms", "yearly", "0.3"],
  ["/legal/privacy", "yearly", "0.3"], ["/legal/tokushoho", "yearly", "0.3"], ["/legal/affiliate", "yearly", "0.3"]];
const esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

export async function sitemap(env) {
  const base = String(config.worker_url || "").replace(/\/$/, "");
  const { results } = await env.DB.prepare(
    "SELECT path, updated_at FROM archive_pages WHERE path != 'index.html' ORDER BY updated_at DESC LIMIT 2000").all();
  const urls = FIXED.map(([p, f, pr]) => `<url><loc>${esc(base + p)}</loc><changefreq>${f}</changefreq><priority>${pr}</priority></url>`)
    .concat(results.map((r) => `<url><loc>${esc(`${base}/incidents/${r.path}`)}</loc><lastmod>${esc(String(r.updated_at).slice(0, 10))}</lastmod><priority>0.7</priority></url>`));
  const xml = `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${urls.join("\n")}\n</urlset>\n`;
  return new Response(xml, { headers: { "content-type": "application/xml; charset=utf-8", "cache-control": "public, max-age=600" } });
}
