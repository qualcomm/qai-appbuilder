// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { UnauthorizedApiError } from "@/api/errors";

const fetchUpdateInfo = vi.fn();
const isDesktopShell = vi.fn(() => false);
vi.mock("@/api/systemUpdate", () => ({
  fetchUpdateInfo: (...a: unknown[]) => fetchUpdateInfo(...a),
}));
vi.mock("@/utils/platform", () => ({ isDesktopShell: () => isDesktopShell() }));

import {
  checkForUpdateNow,
  dismissUpdateNotice,
  resetUpdateNoticeForTests,
  retryUpdateCheck,
  updateChecking,
  setUpdateChannel,
  startUpdateCheck,
  updateChannel,
  updateNotice,
} from "../useUpdateNotice";

/** What the backend answers (401 auth.required) while the user is not signed in. */
const refused = () =>
  new UnauthorizedApiError({
    type: "unauthorized",
    code: "auth.required",
    message: "sign in",
  });

const available = {
  status: "available",
  current: "3.2.1",
  latest: "3.2.2",
  notes: "",
  url: "https://github.com/o/r/releases/latest",
  checked_at: 1,
  can_self_update: false,
  channel: "stable",
  prerelease: false,
};
const beta = {
  ...available,
  latest: "3.3.0-beta.2",
  channel: "beta",
  prerelease: true,
};

async function runCheck(): Promise<void> {
  startUpdateCheck();
  await vi.advanceTimersByTimeAsync(6000);
}

describe("useUpdateNotice", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    localStorage.clear();
    fetchUpdateInfo.mockReset();
    isDesktopShell.mockReturnValue(false);
    resetUpdateNoticeForTests();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("shows a newer release found in the browser", async () => {
    fetchUpdateInfo.mockResolvedValue(available);
    await runCheck();
    expect(updateNotice.value?.latest).toBe("3.2.2");
  });

  it("never checks inside the desktop shell (it updates itself there)", async () => {
    isDesktopShell.mockReturnValue(true);
    await runCheck();
    expect(fetchUpdateInfo).not.toHaveBeenCalled();
    expect(updateNotice.value).toBeNull();
  });

  it("shows nothing when up to date, unknown, or the lookup fails", async () => {
    fetchUpdateInfo.mockResolvedValue({ ...available, status: "up_to_date", latest: "3.2.1" });
    await runCheck();
    expect(updateNotice.value).toBeNull();

    resetUpdateNoticeForTests();
    fetchUpdateInfo.mockRejectedValue(new Error("offline"));
    await runCheck();
    expect(updateNotice.value).toBeNull();
  });

  it("dismiss hides this version only and survives a reload", async () => {
    fetchUpdateInfo.mockResolvedValue(available);
    await runCheck();
    dismissUpdateNotice();
    expect(updateNotice.value).toBeNull();
    expect(localStorage.getItem("qai-update-dismissed")).toBe("3.2.2");

    resetUpdateNoticeForTests(); // "reload"
    await runCheck();
    expect(updateNotice.value).toBeNull();

    resetUpdateNoticeForTests();
    fetchUpdateInfo.mockResolvedValue({ ...available, latest: "3.3.0" }); // a newer one shows again
    await runCheck();
    expect(updateNotice.value?.latest).toBe("3.3.0");
  });

  it("checks only once per page load", async () => {
    fetchUpdateInfo.mockResolvedValue(available);
    startUpdateCheck();
    startUpdateCheck();
    await vi.advanceTimersByTimeAsync(6000);
    expect(fetchUpdateInfo).toHaveBeenCalledTimes(1);
  });

  describe("not signed in yet", () => {
    it("a refused background lookup is retried after sign-in, not given up on", async () => {
      fetchUpdateInfo.mockRejectedValueOnce(refused());
      await runCheck();
      expect(updateNotice.value).toBeNull();

      fetchUpdateInfo.mockResolvedValue(available);
      retryUpdateCheck(); // the auth watcher calls this when the user signs in
      await vi.advanceTimersByTimeAsync(0);
      expect(updateNotice.value?.latest).toBe("3.2.2");
    });

    it("retry does nothing when the first lookup was not refused", async () => {
      fetchUpdateInfo.mockResolvedValue(available);
      await runCheck();
      retryUpdateCheck();
      await vi.advanceTimersByTimeAsync(0);
      expect(fetchUpdateInfo).toHaveBeenCalledTimes(1);
    });
  });

  describe("explicit check (menu item)", () => {
    it("bypasses the server cache and reports a newer version", async () => {
      fetchUpdateInfo.mockResolvedValue(available);
      const r = await checkForUpdateNow();
      expect(fetchUpdateInfo).toHaveBeenCalledWith("stable", true);
      expect(r.kind).toBe("available");
      expect(updateNotice.value?.latest).toBe("3.2.2"); // the strip shows too
    });

    it("brings back a notice the user dismissed earlier", async () => {
      localStorage.setItem("qai-update-dismissed", "3.2.2");
      resetUpdateNoticeForTests();
      fetchUpdateInfo.mockResolvedValue(available);
      expect(updateNotice.value).toBeNull();
      await checkForUpdateNow();
      expect(updateNotice.value?.latest).toBe("3.2.2");
    });

    it("says so when already up to date", async () => {
      fetchUpdateInfo.mockResolvedValue({ ...available, status: "up_to_date", latest: "3.2.1" });
      expect((await checkForUpdateNow()).kind).toBe("up_to_date");
      expect(updateNotice.value).toBeNull();
    });

    it("reports an unreachable release server as unknown, not as up to date", async () => {
      fetchUpdateInfo.mockResolvedValue({ ...available, status: "unknown", latest: null });
      expect((await checkForUpdateNow()).kind).toBe("unknown");
    });

    it("tells the user to sign in on 401 and reports other failures as an error", async () => {
      fetchUpdateInfo.mockRejectedValueOnce(refused());
      expect((await checkForUpdateNow()).kind).toBe("signin");
      fetchUpdateInfo.mockRejectedValueOnce(new Error("boom"));
      expect((await checkForUpdateNow()).kind).toBe("error");
    });

    it("uses the beta channel when opted in, and is busy while it runs", async () => {
      localStorage.setItem("qai-update-channel", "beta");
      resetUpdateNoticeForTests();
      let done: (v: unknown) => void = () => {};
      fetchUpdateInfo.mockImplementationOnce(() => new Promise((r) => (done = r)));
      const p = checkForUpdateNow();
      expect(updateChecking.value).toBe(true);
      expect((await checkForUpdateNow()).kind).toBe("error"); // no second request while one runs
      done(beta);
      expect((await p).kind).toBe("available");
      expect(updateChecking.value).toBe(false);
      expect(fetchUpdateInfo).toHaveBeenCalledTimes(1);
      expect(fetchUpdateInfo).toHaveBeenCalledWith("beta", true);
    });

    it("hands the check to the desktop shell and makes no request of its own", async () => {
      isDesktopShell.mockReturnValue(true);
      const assign = vi.fn();
      vi.stubGlobal("location", { ...window.location, assign });
      expect((await checkForUpdateNow()).kind).toBe("desktop");
      expect(assign).toHaveBeenCalledWith("qai-shell://update/check");
      vi.unstubAllGlobals();
      expect(fetchUpdateInfo).not.toHaveBeenCalled();
    });
  });

  describe("beta channel", () => {
    it("is stable by default and asks for the stable channel", async () => {
      fetchUpdateInfo.mockResolvedValue(available);
      await runCheck();
      expect(updateChannel.value).toBe("stable");
      expect(fetchUpdateInfo).toHaveBeenCalledWith("stable");
    });

    it("opting in is remembered, re-checks at once and announces the beta", async () => {
      fetchUpdateInfo.mockResolvedValue(available);
      await runCheck();
      fetchUpdateInfo.mockResolvedValue(beta);
      setUpdateChannel("beta");
      await vi.advanceTimersByTimeAsync(0);
      expect(fetchUpdateInfo).toHaveBeenLastCalledWith("beta");
      expect(localStorage.getItem("qai-update-channel")).toBe("beta");
      expect(updateNotice.value?.latest).toBe("3.3.0-beta.2");
      expect(updateNotice.value?.prerelease).toBe(true);

      resetUpdateNoticeForTests(); // "reload": the choice is still there
      expect(updateChannel.value).toBe("beta");
    });

    it("opting out drops the beta notice and asks for stable again", async () => {
      localStorage.setItem("qai-update-channel", "beta");
      resetUpdateNoticeForTests();
      fetchUpdateInfo.mockResolvedValue(beta);
      await runCheck();
      expect(updateNotice.value?.latest).toBe("3.3.0-beta.2");

      fetchUpdateInfo.mockResolvedValue({ ...available, status: "up_to_date" });
      setUpdateChannel("stable");
      expect(updateNotice.value).toBeNull(); // gone immediately, before the answer arrives
      await vi.advanceTimersByTimeAsync(0);
      expect(fetchUpdateInfo).toHaveBeenLastCalledWith("stable");
      expect(updateNotice.value).toBeNull();
    });

    it("an answer for a channel the user already left is ignored", async () => {
      let resolveBeta: (v: unknown) => void = () => {};
      fetchUpdateInfo.mockImplementationOnce(
        () => new Promise((r) => (resolveBeta = r)),
      );
      setUpdateChannel("beta"); // slow request for beta ...
      fetchUpdateInfo.mockResolvedValue({ ...available, status: "up_to_date" });
      setUpdateChannel("stable"); // ... the user changes their mind
      await vi.advanceTimersByTimeAsync(0);
      resolveBeta(beta); // the stale beta answer arrives last
      await vi.advanceTimersByTimeAsync(0);
      expect(updateNotice.value).toBeNull();
    });

    it("does not look anything up inside the desktop shell", async () => {
      isDesktopShell.mockReturnValue(true);
      setUpdateChannel("beta");
      await vi.advanceTimersByTimeAsync(10000);
      expect(fetchUpdateInfo).not.toHaveBeenCalled();
    });

    it("an unknown stored value means stable", () => {
      localStorage.setItem("qai-update-channel", "nightly");
      resetUpdateNoticeForTests();
      expect(updateChannel.value).toBe("stable");
    });
  });
});
