const $ = (id) => document.getElementById(id);
const KEY = "lyno_key";
let current = ""; // the URL the result card belongs to

const read = () => localStorage.getItem(KEY) || "";
const typeValue = () => document.querySelector("input[name=type]:checked").value;

function status(text, kind = "") {
  $("status").hidden = !text;
  $("status").textContent = text;
  $("status").className = `status ${kind}`;
}

function askKey() {
  $("keyForm").hidden = false;
  $("keyInput").focus();
}

function arabicError(code, detail) {
  if (code === 401) return "كود الدخول غلط أو ناقص.";
  if (code === 413) return "الملف أكبر من الحد المسموح.";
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
      headers: { "Content-Type": "application/json", "X-API-Key": read() },
      body: JSON.stringify(body),
    });
  } catch {
    throw new Error("مشكلة في الاتصال بالسيرفر.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401) askKey();
    const detail = typeof data.detail === "string" ? data.detail : "";
    const error = new Error(arabicError(response.status, detail));
    error.code = response.status;
    throw error;
  }
  return data;
}

function setType(value) {
  document.querySelector(`input[name=type][value=${value}]`).checked = true;
  $("qualityRow").hidden = value !== "video";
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
  const controls = [$("go"), $("download")];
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
  if (!read()) return askKey();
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

$("download").onclick = () => busy("بحمّل على السيرفر… ممكن ياخد دقيقة", async () => {
  $("save").hidden = true;
  const file = await api("/v1/links", { url: current, type: typeValue(), max_height: Number($("quality").value) });
  $("save").href = file.path;
  $("save").textContent = `احفظ الملف (${(file.size / 1048576).toFixed(1)} MB)`;
  $("save").hidden = false;
  status(`${file.filename} جاهز. اللينك شغال ${file.expires_minutes} دقايق.`);
  $("save").click();
});

document.querySelectorAll("input[name=type]").forEach((radio) => (radio.onchange = () => setType(radio.value)));
$("url").oninput = () => { $("result").hidden = true; status(""); };
$("keyToggle").onclick = () => ($("keyForm").hidden ? askKey() : ($("keyForm").hidden = true));
$("keyForm").onsubmit = (event) => {
  event.preventDefault();
  const key = $("keyInput").value.trim();
  if (!/^[\x21-\x7e]+$/.test(key)) return status("الكود لازم يكون حروف إنجليزي وأرقام.", "error");
  localStorage.setItem(KEY, key);
  $("keyInput").value = "";
  $("keyForm").hidden = true;
  status("اتحفظ الكود.");
};
$("paste").onclick = async () => {
  try {
    $("url").value = (await navigator.clipboard.readText()).trim();
    $("url").oninput();
  } catch {
    $("url").focus();
  }
};
if (!read()) $("keyForm").hidden = false;
