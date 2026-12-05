(() => {
  const panel = document.getElementById('traffikRoster')
  if (!panel) return

  const status = panel.querySelector('[data-roster-status]')
  const list = panel.querySelector('[data-roster-list]')
  const messages = {
    connecting: 'Загружаем мемберов…',
    publishing: 'Обновляем Live from soft…',
    ready: 'Пресеты синхронизированы',
    unconfigured: 'Ожидает подключения Traffik',
    unavailable: 'Traffik временно недоступен',
  }

  function item(tag, content, className) {
    const element = document.createElement(tag)
    if (content) element.textContent = content
    if (className) element.className = className
    return element
  }

  function render(members) {
    const opened = new Set(Array.from(list.querySelectorAll('details[open]'), card => card.dataset.id))
    list.replaceChildren(...members.map(member => {
      const card = item('details', '', 'acct-card traffik-roster-card')
      card.dataset.id = member.id
      card.open = opened.has(member.id)
      const heading = item('summary', member.emoji + ' ' + member.name)
      heading.append(item('small', 'Анкет: ' + member.profiles.length))
      card.append(heading)
      if (member.profiles.length === 0) {
        card.append(item('p', 'Нет сохранённых анкет'))
        return card
      }
      const profiles = item('ul')
      for (const profile of member.profiles) {
        const row = item('li', profile.name)
        if (profile.city) row.append(item('small', ' · ' + profile.city))
        if (profile.premium) row.append(item('small', ' · Premium'))
        profiles.append(row)
      }
      card.append(profiles)
      return card
    }))
  }

  let rendered = ''
  async function refresh() {
    try {
      const response = await fetch('/api/traffik-roster', {cache: 'no-store'})
      if (!response.ok) throw new Error('Traffik roster unavailable')
      const roster = await response.json()
      status.textContent = messages[roster.status] || messages.unavailable
      const serialized = JSON.stringify(roster.members)
      if (serialized !== rendered) {
        render(roster.members)
        rendered = serialized
      }
    } catch {
      status.textContent = messages.unavailable
    }
    window.setTimeout(refresh, 15000)
  }

  void refresh()
})()

