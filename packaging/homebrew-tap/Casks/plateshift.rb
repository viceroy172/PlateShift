cask "plateshift" do
  version "0.18.0"
  sha256 "a57d5a5a32aa0c63dfc140a5e640094f269e241729bdfbbd3be6dc405fc10d47"

  url "https://github.com/viceroy172/PlateShift/releases/download/v#{version}/PlateShift-mac.zip"
  name "PlateShift"
  desc "Convert 3MF projects so they open ready to print on another printer"
  homepage "https://cleland.co.za/PlateShift/"

  livecheck do
    url :url
    strategy :github_latest
  end

  depends_on :macos

  app "PlateShift.app"

  zap trash: [
    "~/.cache/plateshift",
    "~/.config/plateshift",
  ]

  caveats <<~EOS
    PlateShift isn't signed by Apple yet, so macOS won't open it the first time.
    Open it once, click Done, then go to System Settings > Privacy & Security,
    scroll down and click Open Anyway.
  EOS
end
