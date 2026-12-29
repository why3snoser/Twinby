async function describeVerification(account) {
  if (account.telegram_verified === true) {
    return "В локальной записи есть отметка о подтверждении через Telegram.";
  }
  const unknown = "Отметки о подтверждении нет. Причина неизвестна.";
  const profileId = String(account.profile_id ?? "");
  if (account.telegram_verified !== false || !/^\d+$/.test(profileId) ||
      !["localhost", "127.0.0.1", "[::1]"].includes(location.hostname)) return unknown;

  function reasonForProfile(lines) {
    if (!Array.isArray(lines)) return "";
    let inProfile = false;
    let reason = "";
    let result = "";
    for (const line of lines.slice(-500)) {
      if (typeof line !== "string") continue;
      const registered = /^\[\+\] Зарегистрирован (\d+) \(/.exec(line);
      if (registered) {
        inProfile = registered[1] === profileId;
        reason = "";
        if (inProfile) result = "";
        continue;
      }
      if (/^--- анкета \d+\/\d+ для пресета |^\[=\] готово:/.test(line)) inProfile = false;
      if (!inProfile) continue;
      if (line === "[!] TG-сессия не авторизована") {
        reason = "При этой попытке Telegram-сессия не была авторизована. Подтверждение анкеты не состоялось.";
      } else if (line === "[!] ответ не получен (возможно бот Mamba временно сломан)") {
        reason = "Во время этой попытки панель не получила ответ с подтверждением.";
      } else if (line === "[!] deeplink не получен — регистрация прошла, но без верификации") {
        result = "Анкета была зарегистрирована, но в этой попытке панель не получила ссылку на подтверждение.";
        inProfile = false;
      } else if (line === "[!] Telegram verified: False") {
        result = reason || "Попытка подтверждения завершилась неудачно. Точная причина не записана.";
        inProfile = false;
      }
    }
    return result;
  }

  const paths = ["/api/register/status"];
  if (account.preset) paths.unshift("/api/presets/" + encodeURIComponent(account.preset) + "/register/status");
  for (const path of paths) {
    try {
      const response = await fetch(path, {
        mode: "same-origin", cache: "no-store", redirect: "error", signal: AbortSignal.timeout(2500)
      });
      if (!response.ok) continue;
      const job = await response.json();
      const reason = job.ok && reasonForProfile(job.log);
      if (reason) return reason;
    } catch {
      // The previous job may have disappeared, or the local server may have stopped.
    }
  }
  return unknown;
}
