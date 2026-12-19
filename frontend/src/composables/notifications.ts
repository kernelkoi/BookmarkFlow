import { ref } from 'vue'
import { api } from '../api'

const unreadCount = ref(0)

export function useUnreadNotifications() {
  function setUnreadCount(count: number): void {
    unreadCount.value = Math.max(0, count)
  }

  async function refreshUnread(enabled: boolean): Promise<void> {
    if (!enabled) {
      unreadCount.value = 0
      return
    }
    try {
      unreadCount.value = await api.insights.unreadNotificationCount()
    } catch {
      // Non-blocking badge refresh; ignore transient network/startup errors.
    }
  }

  return {
    unreadCount,
    setUnreadCount,
    refreshUnread,
  }
}
