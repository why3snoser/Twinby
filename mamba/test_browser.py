"""Тест GraphQL через CDP: только Csrf-Token (как в реале) + Mamba-Client-Mode."""
import asyncio
import re
from playwright.async_api import async_playwright


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        page = None
        for pg in context.pages:
            if "mamba.ru" in (pg.url or ""):
                page = pg
                break
        if page is None:
            print("[!] вкладка mamba.ru не найдена")
            return

        url = page.url
        print("[debug] вкладка:", url)
        m = re.search(r"mamba\.ru/([a-z]{2})/", url)
        locale = m.group(1) if m else "ru"
        print("[debug] locale:", locale)

        res = await page.evaluate("""
        async (locale) => {
          const cookies = document.cookie.split('; ').reduce((acc, c) => {
            const [k, ...v] = c.split('='); acc[k] = v.join('='); return acc;
          }, {});
          const csrf = cookies['s_post'] || '';

          const r = await fetch(`/api/graphql/?_loc[locale]=${locale}`, {
            method: 'POST',
            credentials: 'include',
            headers: {
              'Content-Type': 'application/json',
              'Accept': '*/*',
              'Csrf-Token': csrf,
              'Mamba-Client': '{"platform":"web","build":852}',
              'Mamba-Client-Mode': 'Background',
              'Mamba-Features': '{"features":"0001000A000C0025000F000300100018001F00200023002400270029002A002B002D002E002F00320033003400360039003F0040","details":"00180007002A0002"}',
            },
            body: JSON.stringify({ query: 'query { eventsCounter { unread } }', variables: {} })
          });
          const text = await r.text();
          return { status: r.status, csrf: csrf, body: text.slice(0, 500) };
        }
        """, locale)
        print("[graphql]", res)

        res2 = await page.evaluate("""
        async (locale) => {
          const cookies = document.cookie.split('; ').reduce((acc, c) => {
            const [k, ...v] = c.split('='); acc[k] = v.join('='); return acc;
          }, {});
          const csrf = cookies['s_post'] || '';

          const r = await fetch(`/api/graphql/?_loc[locale]=${locale}`, {
            method: 'POST',
            credentials: 'include',
            headers: {
              'Content-Type': 'application/json',
              'Accept': '*/*',
              'Csrf-Token': csrf,
              'Mamba-Client': '{"platform":"web","build":852}',
              'Mamba-Client-Mode': 'Background',
              'Mamba-Features': '{"features":"0001000A000C0025000F000300100018001F00200023002400270029002A002B002D002E002F00320033003400360039003F0040","details":"00180007002A0002"}',
            },
            body: JSON.stringify({
              query: `query SearchBasicUsers($criteria: SearchCriteriaInput!, $cursor: Cursor, $limit: Int!) {
                searchBasicUsers(criteria: $criteria, cursor: $cursor, limit: $limit) {
                  users { id }
                  cursor
                }
              }`,
              variables: { criteria: {}, cursor: null, limit: 10 }
            })
          });
          const text = await r.text();
          return { status: r.status, csrf: csrf, body: text.slice(0, 1000) };
        }
        """, locale)
        print("[search]", res2)


if __name__ == "__main__":
    asyncio.run(main())