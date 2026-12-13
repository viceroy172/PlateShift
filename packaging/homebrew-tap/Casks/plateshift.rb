cask "plateshift" do
  version "0.16.2"
  sha256 "71a19c47a66873f1eb0722d2b750430c026f2a0ab312628cbd64861ce25e6850"

  url "https://github.com/viceroy172/PlateShift/releases/download/v#{version}/PlateShift-mac.zip"
  name "PlateShift"
  desc "Convert 3MF projects so they open ready to print on another printer"
  homepage "https://cleland.co.za/PlateShift/"

  livecheck do
    url :url
    strategy :github_latest
  end

  depends_on macos: ">= :big_sur"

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
