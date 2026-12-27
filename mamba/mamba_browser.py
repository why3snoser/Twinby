"""Mamba actions через уже открытый Chrome (CDP): матчи, поиск, лайки, сообщения."""
import asyncio
import json
import re
import time
from pathlib import Path

from playwright.async_api import async_playwright

BASE = "https://www.mamba.ru"
CDP_URL = "http://127.0.0.1:9222"

MAMBA_CLIENT = '{"platform":"web","build":852}'
MAMBA_CLIENT_MODE = "Background"
MAMBA_FEATURES = (
    '{"features":"0001000A000C0025000F000300100018001F00200023002400270029'
    '002A002B002D002E002F00320033003400360039003F0040","details":"00180007002A0002"}'
)

CONTACTS_AND_MATCHES_QUERY = """
query ContactsAndMatches($contactType: ContactType = ALL, $contactsAfter: Cursor, $matchesAfter: Cursor, $contactsLimit: Int, $matchesLimit: Int, $skipContacts: Boolean = false, $skipMatches: Boolean = false, $contactsFromChangeTime: Int, $matchesFromChangeTime: Int) {
  my {
    messenger {
      contactsList @skip(if: $skipContacts) {
        contacts(limit: $contactsLimit, type: $contactType, after: $contactsAfter, fromChangeTime: $contactsFromChangeTime) {
          nodes { ...ChatContactFragment }
          pageInfo { hasNextPage endCursor }
        }
      }
      matchesList: contactsList @skip(if: $skipMatches) {
        contacts(limit: $matchesLimit, type: MATCH, after: $matchesAfter, fromChangeTime: $matchesFromChangeTime) {
          nodes {
            contactId
            userId
            changeTime
            sortTime
            isUnreadMatch
            profile {
              id
              gender
              online { status }
              incognito
              photos { default { id urls { squareSmall } } }
              relations { contact { favoriteByThem } }
            }
          }
          pageInfo { hasNextPage endCursor }
        }
      }
    }
  }
}
fragment ChatContactFragment on ChatContact {
  contactId
  userId
  changeTime
  sortTime
  superLike
  unreadReactions
  newMessagesCount
  messagesCount
  favorite
  support
  autoDeleteDate
  isMutedByMe
  isNewConversation
  historyWasErasedFrom
  lastMessage { postedAt new my text type }
  profile {
    id
    name
    gender
    verification { verifiedAccount verifiedPhotos }
    vip { active badge { visible } }
    incognito
    deletedOnly
    banned
    bot
    online { status }
    photos { default { urls { squareSmall } } }
    age
    relations { contact { favoriteByThem } }
  }
}
"""


class MambaBrowser:
    def __init__(self, page):
        self.page = page

    async def _locale(self) -> str:
        m = re.search(r"mamba\.ru/([a-z]{2})/", self.page.url or "")
        return m.group(1) if m else "ru"

    async def gql(self, query: str, variables: dict, operation_name: str | None = None) -> dict:
        locale = await self._locale()
        result = await self.page.evaluate(
            """
            async ({query, variables, operationName, locale}) => {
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
                body: JSON.stringify({ query, variables, operationName })
              });
              const text = await r.text();
              let data = null;
              try { data = JSON.parse(text); } catch (e) { data = { raw: text.slice(0, 1000) }; }
              return { status: r.status, data };
            }
            """,
            {"query": query, "variables": variables, "operationName": operation_name, "locale": locale},
        )
        if result["status"] != 200:
            raise RuntimeError(f"GraphQL {result['status']}: {result['data']}")
        return result["data"]

    async def get_matches(self, limit: int = 100) -> list[dict]:
        now = int(time.time())
        data = await self.gql(
            CONTACTS_AND_MATCHES_QUERY,
            {
                "contactType": "ALL",
                "contactsLimit": limit,
                "matchesLimit": limit,
                "skipContacts": False,
                "skipMatches": False,
                "contactsFromChangeTime": now - 86400,
            },
            operation_name="ContactsAndMatches",
        )
        nodes = (
            data.get("data", {})
                .get("my", {})
                .get("messenger", {})
                .get("matchesList", {})
                .get("contacts", {})
                .get("nodes", [])
        )
        return nodes or []

    async def like(self, user_id: int) -> bool:
        q = """
        mutation ContactsAddToFav($usersIds: [UserId!]!) {
          contactsAddToFav(usersIds: $usersIds) { mutationId }
        }
        """
        try:
            await self.gql(q, {"usersIds": [user_id]}, operation_name="ContactsAddToFav")
            return True
        except Exception as e:
            print(f"[like] {user_id}: {e}")
            return False

    async def send_message(self, user_id: int, text: str) -> bool:
        q = """
        mutation SendMessage($userId: UserId!, $text: String!) {
          messengerSendMessage(userId: $userId, text: $text) { mutationId }
        }
        """
        # ВНИМАНИЕ: точное имя мутации и аргументы неизвестны — это заглушка.
        try:
            await self.gql(q, {"userId": user_id, "text": text}, operation_name="SendMessage")
            return True
        except Exception as e:
            print(f"[msg] {user_id}: {e}")
            return False


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(CDP_URL)
        context = browser.contexts[0]
        page = None
        for pg in context.pages:
            if "mamba.ru" in (pg.url or ""):
                page = pg
                break
        if page is None:
            print("[!] вкладка mamba.ru не найдена")
            return

        print("[debug] вкладка:", page.url)
        mb = MambaBrowser(page)

        # 1) матчи
        matches = await mb.get_matches(limit=100)
        print(f"[matches] получено: {len(matches)}")
        for m in matches[:5]:
            print("[match]", m.get("userId"), m.get("profile", {}).get("name"))


if __name__ == "__main__":
    asyncio.run(main())