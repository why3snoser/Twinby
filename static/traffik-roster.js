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

  const dialog = item('dialog', '', 'traffik-profile-dialog')
  const title = item('h3')
  title.id = 'traffik-profile-title'
  dialog.setAttribute('aria-labelledby', title.id)
  const info = item('dl')
  const form = item('form')
  form.method = 'dialog'
  const close = item('button', 'Закрыть', 'copy-btn')
  close.autofocus = true
  form.append(close)
  dialog.append(title, info, form)
  panel.append(dialog)

  let selected = null
  let opener = null

  function displayName(profile) {
    return Number.isInteger(profile.preset_number)
      ? '№ ' + profile.preset_number + ' · ' + profile.name
      : profile.name
  }

  function premiumLabel(profile) {
    return profile.traffik_premium ? 'Premium · Traffik' : profile.premium ? 'Premium' : ''
  }

  function showFields(member, profile) {
    title.textContent = displayName(profile)
    info.replaceChildren(...[
      ['Участник', member.name],
      ['Город', profile.city || '—'],
      ['Подписка', premiumLabel(profile) || 'Обычная'],
    ].map(([label, value]) => {
      const field = item('div')
      field.append(item('dt', label), item('dd', value))
      return field
    }))
  }

  dialog.addEventListener('close', () => {
    selected = null
    opener?.focus({preventScroll: true})
    opener = null
  })

  function render(members) {
    const opened = new Set(Array.from(list.querySelectorAll('details[open]'), card => card.dataset.id))
    let currentButton = null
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
      const profiles = item('ul', '', 'traffik-roster-profiles')
      for (const profile of member.profiles) {
        const row = item('li')
        const button = item('button', '', 'traffik-profile-button')
        button.type = 'button'
        button.setAttribute('aria-haspopup', 'dialog')
        const caption = item('span', '', 'traffik-profile-caption')
        caption.append(item('b', displayName(profile)))
        if (profile.city) caption.append(item('small', profile.city))
        button.append(caption)
        const premium = premiumLabel(profile)
        if (premium) button.append(item('small', premium, 'traffik-profile-premium'))
        const arrow = item('span', '›', 'traffik-profile-arrow')
        arrow.setAttribute('aria-hidden', 'true')
        button.append(arrow)
        button.addEventListener('click', () => {
          selected = {memberId: member.id, profileId: profile.id}
          opener = button
          showFields(member, profile)
          dialog.showModal()
        })
        if (selected?.memberId === member.id && selected.profileId === profile.id) {
          currentButton = button
          showFields(member, profile)
        }
        row.append(button)
        profiles.append(row)
      }
      card.append(profiles)
      return card
    }))
    if (selected) {
      if (currentButton) opener = currentButton
      else dialog.close()
    }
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

