(() => {
  const panel = document.getElementById('traffikRoster')
  if (!panel) return

  const status = panel.querySelector('[data-roster-status]')
  const messages = {
    connecting: 'Загружаем мемберов…',
    publishing: 'Обновляем Live from soft…',
    ready: 'Пресеты синхронизированы',
    summary_only: 'Подключена только сводка Traffik. Требуется обновление SQL.',
    unconfigured: 'Ожидает подключения Traffik',
    unavailable: 'Traffik временно недоступен',
  }

  /* Legacy read-only roster renderer, superseded by the unified preset list.
  function item(tag, content, className) {
    const element = document.createElement(tag)
    if (content) element.textContent = content
    if (className) element.className = className
    return element
  }

  function render(members, accountsByRef) {
    const opened = new Set(Array.from(list.querySelectorAll('details[open]'), card => card.dataset.id))
    list.replaceChildren(...members.map(member => {
      const card = item('details', '', 'acct-card traffik-roster-card')
      card.dataset.id = member.id
      card.open = opened.has(member.id)
      const profiles = member.profiles.flatMap(profile => {
        const saved = profile.account_ref && accountsByRef.get(profile.account_ref)
        return saved?.account.preset && saved.account.traffik_profile_id === profile.id ? [{profile, ...saved}] : []
      })
      profiles.sort((left, right) => Number(Boolean(right.account.premium)) - Number(Boolean(left.account.premium))
        || (left.account.preset_number ?? Infinity) - (right.account.preset_number ?? Infinity))
      const heading = item('summary', member.emoji + ' ' + member.name)
      heading.append(item('small', 'Анкет: ' + profiles.length))
      card.append(heading)
      if (!profiles.length) {
        card.append(item('p', 'Нет сохранённых анкет'))
        return card
      }
      const rows = item('ul', '', 'traffik-roster-profiles')
      for (const {profile, account, label} of profiles) {
        const row = item('li')
        row.innerHTML = renderPresetAccountCard(label, account, profile.traffik_premium)
        rows.append(row)
      }
      card.append(rows)
      return card
    }))
    renderLiveAccountStats()
    void refreshAccountStats()
  }

  */
  let rendered = ''
  async function refresh() {
    try {
      const response = await fetch('/api/traffik-roster', {cache: 'no-store'})
      if (!response.ok) throw new Error('Traffik roster unavailable')
      const roster = await response.json()
      status.textContent = messages[roster.status] || messages.unavailable
      if (roster.status === 'ready' || roster.status === 'summary_only') {
        const changed = JSON.stringify(TRAFFIK_MEMBERS) !== JSON.stringify(roster.members)
        TRAFFIK_MEMBERS = roster.members
        await loadAccountsCache()
        if (changed) {
          const presetsResponse = await fetch('/api/presets', {cache: 'no-store'})
          if (presetsResponse.ok) {
            const remotePresets = await presetsResponse.json()
          for (const [name, config] of Object.entries(remotePresets)) {
            if (!(name in PRESETS) && TRAFFIK_MEMBERS.some(member => member.name === name)) PRESETS[name] = config
          }
          }
          renderPresets()
        }
      }
      const accountsByRef = new Map(Object.entries(ACCOUNTS_CACHE)
        .map(([label, account]) => [account.traffik_account_ref, {label, account}]))
      const cardState = roster.members.flatMap(member => member.profiles.map(profile => {
        const account = accountsByRef.get(profile.account_ref)?.account
        return account && [account.preset, account.city, account.location_name, account.lat, account.lon,
          account.jwt, Boolean(account.vk_id), Boolean(account.vk_pass), account.verified, account.dead,
          account.premium, account.subscription_email]
      }))
      const serialized = JSON.stringify([roster.members, cardState])
      if (serialized !== rendered) {
        renderPresets()
        rendered = serialized
      }
    } catch {
      status.textContent = messages.unavailable
    } finally {
      window.setTimeout(refresh, 15000)
    }
  }

  void refresh()
})()
