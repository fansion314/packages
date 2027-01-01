class BwAgent < Formula
  desc "Headless Bitwarden vault client and SSH agent"
  homepage "https://github.com/fansion314/bw-agent"
  url "https://github.com/fansion314/bw-agent/releases/download/v0.1.0/bw-agent-0.1.0-macos-arm64-r1.tar.gz"
  version "0.1.0"
  revision 1
  sha256 "539db0202259d43e7b332bae31ed43f313f5ca39c9d92b2043f5f96e8964a2c1"
  license "GPL-3.0-only"

  depends_on arch: :arm64
  depends_on macos: :sequoia
  deny_network_access! :test

  def install
    bin.install "bw-agent"
    doc.install "README.md", "LICENSE", "docs"
  end

  test do
    require "json"
    require "open3"

    executable = (bin/"bw-agent").to_s
    system "/usr/bin/codesign", "--verify", "--strict", executable
    signature, result = Open3.capture2e("/usr/bin/codesign", "-dv", "--verbose=4", executable)
    assert result.success?, signature
    assert_match(/^Identifier=world\.fansionia\.bw-agent$/, signature)
    assert_match(/^Signature=adhoc$/, signature)
    assert_equal "bw-agent 0.1.0", shell_output("#{executable} --version").strip

    data = testpath.realpath/"isolated"
    assert_operator (data/"run/control.sock").to_s.bytesize, :<=, 100
    log = testpath/"daemon.log"
    command = [executable, "--data-dir", data.to_s, "--json", "daemon"]
    pid = spawn(*command, "run", out: log.to_s, err: [:child, :out])
    daemon = Process.detach(pid)
    begin
      status = nil
      100.times do
        break unless daemon.alive?

        output, result = Open3.capture2e(*command, "status")
        if result.success?
          status = JSON.parse(output)
          break
        end
        sleep 0.1
      end
      refute_nil status, log.read
      assert_equal pid, status.fetch("pid")
      assert_equal (data/"run/agent.sock").to_s, status.fetch("ssh_socket")
      assert_equal "manual", status.fetch("unlock_mode")
      assert_nil status.fetch("vault").fetch("email")
      assert_equal false, status.fetch("vault").fetch("unlocked")
      system(*command, "stop")
      assert daemon.join(5)&.value&.success?, log.read
    ensure
      if daemon.alive?
        begin
          Process.kill("KILL", pid)
        rescue Errno::ESRCH
          nil
        end
        daemon.join
      end
    end
  end
end
