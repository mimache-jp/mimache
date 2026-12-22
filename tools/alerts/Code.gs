/**
 * みまチェ：Google アラートのメールから、見出しと URL だけを取り出して、みまチェの巡回に渡す。
 * 運営用の Gmail（mimache.support@gmail.com）の Google Apps Script で動かす。鍵は使わない
 * （Google の ID トークンで名乗り、みまチェの側で運営用の Gmail かどうかを確かめる）。
 * 使い方は tools/alerts/README.md。最初に setup を1回だけ実行する。
 */
var WORKER = "https://mimache-worker.mimache-support.workers.dev/inbox/alerts";
var QUERY = "from:googlealerts-noreply@google.com newer_than:2d";
// Gmail は同じアラートのメールを1つのスレッドにまとめるので、スレッドではなくメール1通ずつ、
// 前回送ったメールの時刻（スクリプトのプロパティ last）より新しいものだけを送る。同じ URL はみまチェの側で1回にまとめる

/** 最初に1回だけ実行：10分ごとに run が動くようにする（同じものが2つできないよう、前のものを消してから作る） */
function setup() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === "run") ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger("run").timeBased().everyMinutes(10).create();
  run();
}

/** 10分ごと：前回より新しいアラートのメールから、見出しと URL を取り出して送る */
function run() {
  var props = PropertiesService.getScriptProperties();
  var last = Number(props.getProperty("last") || 0);
  var newest = last;
  var items = [];
  GmailApp.search(QUERY, 0, 50).forEach(function (th) {
    th.getMessages().forEach(function (m) {
      var t = m.getDate().getTime();
      if (t <= last) return;
      items = items.concat(extract(m.getBody(), m.getDate()));
      if (t > newest) newest = t;
    });
  });
  for (var i = 0; i < items.length; i += 100) {
    var res = UrlFetchApp.fetch(WORKER, {
      method: "post",
      contentType: "application/json",
      headers: { Authorization: "Bearer " + ScriptApp.getIdentityToken() },
      payload: JSON.stringify({ items: items.slice(i, i + 100) }),
      muteHttpExceptions: true,
    });
    if (res.getResponseCode() !== 200) {
      console.log("みまチェに送れませんでした：" + res.getResponseCode());
      return;                                   // 送れなかったものは、次の回にもう一度送る（last を進めない）
    }
  }
  if (newest > last) props.setProperty("last", String(newest));
}

/** アラートのメールの本文から、記事の見出しと URL（Google の転送 URL の中の url=）を取り出す */
function extract(html, date) {
  var out = [];
  var re = /<a[^>]+href="(https:\/\/www\.google\.com\/url\?[^"]+)"[^>]*>([\s\S]*?)<\/a>/g;
  var m;
  while ((m = re.exec(html)) !== null) {
    var href = m[1].replace(/&amp;/g, "&");
    var u = /[?&]url=([^&]+)/.exec(href);
    if (!u) continue;
    var url = decodeURIComponent(u[1]);
    var title = m[2].replace(/<[^>]*>/g, "").replace(/&amp;/g, "&").replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/\s+/g, " ").trim();
    if (url.indexOf("https://") !== 0 || /(^|\.)google\.com\//.test(url.replace("https://", "")) || title.length < 8) continue;
    out.push({ title: title, url: url, at: date.toISOString() });
  }
  return out;
}
