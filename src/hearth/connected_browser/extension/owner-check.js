// This is the person's tab. Never attach, inspect, navigate or close it. Closing it
// signals a single retry in the original reader tab, subject to normal admission.
export class OwnerCheck {
  constructor(read, changed, finish) {
    this.read = read;
    this.changed = changed;
    this.finish = finish;
    this.opened = false;
    this.id = crypto.randomUUID();
  }

  state() {
    return {id: this.id, url: this.read.url, opened: this.opened, until: this.read.captureDeadline};
  }

  async open(id) {
    if (this.opened || this.id !== id) throw Error('This check is no longer available.');
    this.opened = true;
    try {
      const url = this.read.url;
      if (!await this.read.granted(new URL(url).origin) || this.read.check !== this ||
          this.read.reason || Date.now() >= this.read.captureDeadline) {
        throw Error('The read ended or site access changed.');
      }
      const tab = await chrome.tabs.create({url, active: true});
      this.tabId = tab.id;
    } catch (error) {
      this.opened = false;
      throw error;
    } finally {
      this.changed();
    }
  }

  closed(id) {
    if (id === this.tabId) this.finish('retry');
  }
}
