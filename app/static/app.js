const $ = (id) => document.getElementById(id);
let current = ""; // the URL the result card belongs to

const typeValue = () => document.querySelector("input[name=type]:checked").value;

function status(text, kind = "") {
  $("status").hidden = !text;
  $("status").textContent = text;
  $("status").className = `status ${kind}`;
}

function arabicError(code, detail) {
  if (code === 413) return "الملف أكبر من الحد المسموح.";
  if (/hourly limit/i.test(detail)) return "وصلت للحد الأقصى في الساعة، جرّب بعدين.";
  if (code === 429) return "فيه تحميلات كتير دلوقتي، جرّب كمان شوية.";
  if (code === 504) return "التحميل أخد وقت طويل.";
  if (/not a bot/i.test(detail)) return "الموقع ده بيطلب تأكيد إنك مش روبوت ورفض السيرفر. جرّب تاني بعد شوية.";
  if (/log(ged)?[- ]?in|sign in|cookies|private/i.test(detail)) return "المحتوى ده محتاج تسجيل دخول، مش هينفع يتحمّل.";
  if (/unsupported url/i.test(detail)) return "اللينك ده مش مدعوم كفيديو. لو هو ملف، اختار «ملف مباشر».";
  if (/not allowed|blocked/i.test(detail)) return "العنوان ده غير مسموح.";
  if (/playlist/i.test(detail)) return "دي قائمة تشغيل، اختار فيديو واحد منها.";
  return `ماقدرتش أحمّل اللينك ده. ${detail}`;
}

async function api(path, body) {
  let response;
  try {
    response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    throw new Error("مشكلة في الاتصال بالسيرفر.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : "";
    const error = new Error(arabicError(response.status, detail));
    error.code = response.status;
    throw error;
  }
  return data;
}

function hideDirect() {
  $("direct").hidden = $("directHelp").hidden = true;
}

function setType(value) {
  hideDirect();
  document.querySelector(`input[name=type][value=${value}]`).checked = true;
  $("qualityRow").hidden = value !== "video";
  $("audioRow").hidden = value !== "audio";
  $("save").hidden = true;
}

function duration(seconds) {
  if (!seconds) return "";
  const s = Math.round(seconds);
  const clock = [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60];
  if (!clock[0]) clock.shift();
  return clock.map((n, i) => (i ? String(n).padStart(2, "0") : n)).join(":");
}

function show(url, info) {
  current = url;
  const list = info.type === "playlist";
  $("title").textContent = info.title || url;
  $("meta").textContent = [info.uploader, duration(info.duration), list && `${info.entries.length} فيديو`].filter(Boolean).join(" · ");
  $("thumb").hidden = !info.thumbnail;
  if (info.thumbnail) $("thumb").src = info.thumbnail;
  $("options").hidden = list;
  $("save").hidden = true;
  hideDirect();
  $("entries").replaceChildren(...(list ? info.entries : []).map((entry) => {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "ghost";
    button.dir = "auto";
    button.textContent = entry.title || entry.url;
    button.onclick = () => { $("url").value = entry.url; $("linkForm").requestSubmit(); };
    item.append(button);
    return item;
  }));
  $("result").hidden = false;
}

async function busy(message, work) {
  const controls = [$("go"), $("download"), $("viaServer")];
  controls.forEach((c) => (c.disabled = true));
  status(message, "busy");
  try {
    await work();
  } catch (error) {
    status(error.message, "error");
  } finally {
    controls.forEach((c) => (c.disabled = false));
  }
}

$("linkForm").onsubmit = (event) => {
  event.preventDefault();
  const url = $("url").value.trim();
  $("result").hidden = true;
  busy("بدوّر على المحتوى…", async () => {
    try {
      const info = await api("/v1/info", { url });
      setType("video");
      show(url, info);
      status("");
    } catch (error) {
      if (error.code !== 422) throw error;
      // Not a media page: still offer it as a plain file.
      setType("file");
      show(url, { type: "media" });
      status(error.message, "error");
    }
  });
};

$("download").onclick = () => busy("بجيب الرابط…", async () => {
  $("save").hidden = true;
  hideDirect();
  // Failing to get a direct address is fine: the server download still works.
  const found = typeValue() === "video"
    ? await api("/v1/direct", { url: current, max_height: Number($("quality").value) }).catch(() => ({}))
    : {};
  if (!found.url) return serverDownload();
  $("direct").href = found.url;
  $("direct").hidden = $("directHelp").hidden = false;
  status("الرابط جاهز، والفيديو هينزل من المنصة لجهازك على طول.");
});

$("viaServer").onclick = () => busy("بحمّل على السيرفر…", serverDownload);

async function serverDownload() {
  status("بحمّل على السيرفر… ممكن ياخد دقيقة", "busy");
  const id = Math.random().toString(36).slice(2) + Date.now().toString(36);
  const bar = $("progress");
  bar.removeAttribute("value"); // moving bar until the size is known
  bar.hidden = false;
  const poll = setInterval(async () => {
    const data = await fetch(`/v1/progress/${id}`).then((r) => r.json()).catch(() => ({}));
    if (data.percent > 0) {
      bar.value = data.percent;
      status(data.percent < 99 ? `بحمّل على السيرفر… ${data.percent}%` : "بجهّز الملف…", "busy");
    }
  }, 1000);
  let file;
  try {
    file = await api("/v1/links", {
      url: current, type: typeValue(), max_height: Number($("quality").value),
      audio_format: $("audioFormat").value, progress_id: id,
    });
  } finally {
    clearInterval(poll);
    bar.hidden = true;
  }
  $("save").href = file.path;
  $("save").textContent = `احفظ الملف (${(file.size / 1048576).toFixed(1)} MB)`;
  $("save").hidden = false;
  status(`${file.filename} جاهز. اللينك شغال ${file.expires_minutes} دقايق تقريباً.`);
  $("save").click();
}

document.querySelectorAll("input[name=type]").forEach((radio) => (radio.onchange = () => setType(radio.value)));
$("url").oninput = () => { $("result").hidden = true; status(""); };
$("paste").onclick = async () => {
  try {
    $("url").value = (await navigator.clipboard.readText()).trim();
    $("url").oninput();
  } catch {
    $("url").focus();
  }
};

// The API section: one endpoint and a ready snippet per platform.
const PLATFORMS = [
  ["youtube", "YouTube", "https://youtu.be/VIDEO_ID"],
  ["tiktok", "TikTok", "https://www.tiktok.com/@user/video/ID"],
  ["instagram", "Instagram", "https://www.instagram.com/reel/ID/"],
  ["facebook", "Facebook", "https://www.facebook.com/watch/?v=ID"],
  ["x", "X (Twitter)", "https://x.com/user/status/ID"],
  ["pinterest", "Pinterest", "https://www.pinterest.com/pin/ID/"],
  ["twitch", "Twitch", "https://clips.twitch.tv/CLIP"],
  ["soundcloud", "SoundCloud", "https://soundcloud.com/user/track"],
  ["dailymotion", "Dailymotion", "https://www.dailymotion.com/video/ID"],
];
const LANGS = ["cURL", "JavaScript", "Python"];
let platform = PLATFORMS[0];
let lang = LANGS[0];

function snippet() {
  const [id, , example] = platform;
  const url = `${location.origin}/api/${id}`;
  const body = JSON.stringify(id === "soundcloud" ? { url: example, type: "audio" } : { url: example });
  if (lang === "cURL")
    return `curl -X POST "${url}" \\\n  -H "Content-Type: application/json" \\\n  -d '${body}' \\\n  -OJ --fail-with-body`;
  if (lang === "JavaScript")
    return `// Node 18+\nimport { writeFile } from "node:fs/promises";\n\nconst res = await fetch("${url}", {\n  method: "POST",\n  headers: { "Content-Type": "application/json" },\n  body: JSON.stringify(${body}),\n});\nif (!res.ok) throw new Error(await res.text());\nawait writeFile("download.${id === "soundcloud" ? "mp3" : "mp4"}", Buffer.from(await res.arrayBuffer()));`;
  return `import requests\n\nres = requests.post(\n    "${url}",\n    json=${body},\n    timeout=900,\n)\nres.raise_for_status()\nwith open("download.${id === "soundcloud" ? "mp3" : "mp4"}", "wb") as f:\n    f.write(res.content)`;
}

function chips(box, items, label, selected, pick) {
  box.replaceChildren(...items.map((item) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label(item);
    button.setAttribute("aria-pressed", item === selected);
    button.onclick = () => { pick(item); renderApi(); };
    return button;
  }));
}

function renderApi() {
  chips($("platforms"), PLATFORMS, (p) => p[1], platform, (p) => (platform = p));
  chips($("langs"), LANGS, (l) => l, lang, (l) => (lang = l));
  $("endpoint").textContent = `${location.origin}/api/${platform[0]}`;
  $("snippet").textContent = snippet();
}

document.querySelectorAll("[data-copy]").forEach((button) => {
  button.onclick = async () => {
    const id = button.dataset.copy;
    const text = $(id).textContent;
    try {
      await navigator.clipboard.writeText(text);
      button.textContent = "اتنسخ";
    } catch {
      button.textContent = "ماتنسخش";
    }
    setTimeout(() => (button.textContent = "نسخ"), 1500);
  };
});
renderApi();

$("searchApi").textContent = `curl "${location.origin}/api/tiktok/search?q=chess"`;
$("searchForm").onsubmit = async (event) => {
  event.preventDefault();
  $("searchGo").disabled = true;
  $("searchResults").replaceChildren();
  $("searchStatus").textContent = "بدوّر…";
  try {
    const response = await fetch(`/api/tiktok/search?q=${encodeURIComponent($("words").value.trim())}`);
    if (response.status === 503) throw new Error("البحث لسه مش متفعّل.");
    if (response.status === 429) throw new Error("وصلت للحد الأقصى، جرّب بعدين.");
    if (!response.ok) throw new Error("البحث مااشتغلش، جرّب تاني.");
    const { results } = await response.json();
    $("searchStatus").textContent = results.length ? `${results.length} نتيجة` : "مفيش نتايج.";
    $("searchResults").replaceChildren(...results.map((found) => {
      const item = document.createElement("li");
      if (found.thumbnail) {
        const image = Object.assign(document.createElement("img"), { src: found.thumbnail, alt: "", referrerPolicy: "no-referrer" });
        item.append(image);
      }
      const link = Object.assign(document.createElement("a"), { href: found.url, textContent: found.title || found.url, target: "_blank", rel: "noreferrer noopener", dir: "auto" });
      const button = Object.assign(document.createElement("button"), { type: "button", className: "ghost", textContent: "تحميل" });
      button.onclick = () => {
        $("url").value = found.url;
        $("linkForm").requestSubmit();
        $("linkForm").scrollIntoView({ behavior: "smooth" });
      };
      item.append(link, button);
      return item;
    }));
  } catch (error) {
    $("searchStatus").textContent = error.message;
  } finally {
    $("searchGo").disabled = false;
  }
};
