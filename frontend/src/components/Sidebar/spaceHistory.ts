// The conversation history block (and the 58% height cap it puts on the nav
// groups) belongs to the assistant page only. Daily work pages such as /inbox
// and /reviews keep every nav group fully visible.
export const shouldShowHistory = (space: string, isAssistant: boolean) =>
  space === "daily" && isAssistant
