/** Leave the SPA for a server-rendered flow (single sign-on); an object so tests can replace it. */
export const browser = {
  assign(url: string) {
    globalThis.location.assign(url);
  },
};
