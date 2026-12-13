<#
みまチェ：GitHub Secrets に鍵を入れるスクリプト（このPCで動かすのはこれだけ）

  引数なし                     … 入っている／まだ の一覧だけ表示（値は表示しない）
  .\scripts\secrets.ps1 -Missing   … まだ入っていない鍵を順に聞いて入れる
  .\scripts\secrets.ps1 -All       … すべての鍵を順に聞く（Enter だけで今の値のまま）
  .\scripts\secrets.ps1 LINE_CHANNEL_TOKEN STRIPE_SECRET_KEY   … 指定した鍵だけ入れ直す

入力は伏せ字で受け取り、値は画面にもファイルにも残しません。
#>
param(
  [Parameter(ValueFromRemainingArguments = $true)][string[]]$Names,
  [switch]$All,
  [switch]$Missing
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$config = Get-Content -Raw -Encoding UTF8 (Join-Path $root "config\public.json") | ConvertFrom-Json
$repo = $config.github_repo

# 名前、必須かどうか、どこで手に入れるか
$secrets = [ordered]@{
  "LINE_CHANNEL_SECRET"     = @($true,  "LINE Developers → Messaging API チャネル → チャネル基本設定 → チャネルシークレット")
  "LINE_CHANNEL_TOKEN"      = @($true,  "LINE Developers → Messaging API チャネル → Messaging API設定 → チャネルアクセストークン（長期）")
  "LINE_LOGIN_CHANNEL_ID"   = @($false, "config/public.json にもあるので任意。LINE Developers → LINEログイン チャネル → チャネルID")
  "OPERATOR_USER_ID"        = @($true,  "運営者自身のLINEユーザーID。公式アカウントに「ユーザーID」と送ると返ってくる")
  "DELIVER_TOKEN"           = @($true,  "Worker と巡回の合言葉。空のまま Enter で自動で作る")
  "CLOUDFLARE_API_TOKEN"    = @($true,  "Cloudflare → My Profile → API Tokens（権限は下の説明）")
  "CLOUDFLARE_ACCOUNT_ID"   = @($false, "config/public.json にもあるので任意")
  "GH_DISPATCH_TOKEN"       = @($true,  "GitHub → Settings → Developer settings → Fine-grained tokens（権限は下の説明）")
  "STRIPE_SECRET_KEY"       = @($false, "Stripe → 開発者 → APIキー → シークレットキー（本番は sk_live_、テストは sk_test_）")
  "STRIPE_TEST_SECRET_KEY"  = @($false, "任意。本番キーと別にテスト用キーも置くとき（sk_test_）")
  "STRIPE_WEBHOOK_SECRET"   = @($false, "ふつうは入れなくてよい。Actions の stripe-setup が自動で入れる")
  "ANTHROPIC_API_KEY"       = @($true,  "console.anthropic.com → API Keys（公式発表の読み取りに使う）")
  "X_API_KEY"               = @($false, "SNS の自動投稿（sns-post）で X に投稿するとき。developer.x.com → アプリ → Keys and tokens → API Key")
  "X_API_SECRET"            = @($false, "同上の API Key Secret")
  "X_ACCESS_TOKEN"          = @($false, "同上の Access Token（User authentication settings を Read and write にしてから作る）")
  "X_ACCESS_SECRET"         = @($false, "同上の Access Token Secret")
  "THREADS_ACCESS_TOKEN"    = @($false, "SNS の自動投稿でスレッズに投稿するとき。Meta for Developers → アプリ → Threads API の長期アクセストークン（60日。毎週自動で延長します）")
  "THREADS_USER_ID"         = @($false, "同上のスレッズのユーザーID（数字）")
}

function Show-Help($name) {
  if ($name -eq "CLOUDFLARE_API_TOKEN") {
    Write-Host "  作り方：Create Token → Custom token。Account の権限に次の4つを付ける"
    Write-Host "    Workers Scripts:Edit / D1:Edit / Workers R2 Storage:Edit / Account Settings:Read"
    Write-Host "    Account Resources は自分のアカウントだけにする"
  }
  if ($name -eq "GH_DISPATCH_TOKEN") {
    Write-Host "  作り方：Generate new token → Repository access は $repo だけ"
    Write-Host "    Permissions → Repository permissions で Actions:Read and write と Secrets:Read and write と Variables:Read and write（公開の go-live が DRY_RUN を変えるのに使う）"
    Write-Host "    有効期限は最長（1年）にし、切れる前に作り直して入れ直す"
  }
}

# gh（GitHub CLI）があるか
if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
  Write-Host "GitHub CLI（gh）が入っていません。PowerShell で次を実行してから、開き直してください："
  Write-Host "  winget install --id GitHub.cli -e"
  Write-Host "  gh auth login"
  exit 1
}
gh auth status *> $null
if ($LASTEXITCODE -ne 0) {
  Write-Host "GitHub にログインしていません。次を実行してください：  gh auth login"
  exit 1
}

function Get-Existing {
  $list = gh secret list --repo $repo --json name | ConvertFrom-Json
  return @($list | ForEach-Object { $_.name })
}

function Show-Status {
  $have = Get-Existing
  Write-Host ""
  Write-Host "GitHub Secrets（$repo）"
  foreach ($k in $secrets.Keys) {
    $state = if ($have -contains $k) { "入っている" } else { "まだ" }
    $need = if ($secrets[$k][0]) { "必須" } else { "任意" }
    Write-Host ("  {0,-24} {1,-6} {2}" -f $k, $state, $need)
  }
  Write-Host ""
}

function Test-CloudflareToken($token) {
  # R2 の権限があるかを、バケット一覧を読んで確かめる（トークンは Cloudflare にだけ送る）
  try {
    $h = @{ Authorization = "Bearer $token" }
    Invoke-RestMethod -Headers $h -Uri ("https://api.cloudflare.com/client/v4/accounts/{0}/r2/buckets" -f $config.cloudflare_account_id) | Out-Null
    Write-Host "  R2 の権限：OK"
  } catch {
    $msg = "$($_.ErrorDetails.Message)"
    if ($msg -match "10042") {
      Write-Host "  R2 がまだ有効になっていません。Cloudflare の画面で R2 を有効にしてください（README の手作業）"
    } else {
      Write-Host "  このトークンでは R2 を使えません（週1回のバックアップに必要）。作り直してください："
      Show-Help "CLOUDFLARE_API_TOKEN"
    }
  }
}

function Set-One($name) {
  Write-Host ""
  Write-Host "[$name] $($secrets[$name][1])"
  Show-Help $name
  $secure = Read-Host "  値を貼り付けて Enter（何も入れずに Enter で変更しない）" -AsSecureString
  $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
  try {
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
  } finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
  }
  if ([string]::IsNullOrEmpty($plain) -and $name -eq "DELIVER_TOKEN") {
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $plain = ([BitConverter]::ToString($bytes)).Replace("-", "").ToLower()
    Write-Host "  自動で作りました"
  }
  if ([string]::IsNullOrEmpty($plain)) { Write-Host "  変更しませんでした"; return }
  $plain = $plain.Trim()
  if ($name -eq "CLOUDFLARE_API_TOKEN") { Test-CloudflareToken $plain }
  gh secret set $name --repo $repo --body $plain *> $null
  $ok = $LASTEXITCODE -eq 0
  $plain = $null
  if ($ok) { Write-Host "  入れました" } else { Write-Host "  入れられませんでした（gh のログインと権限を確認してください）" }
}

if (-not $All -and -not $Missing -and -not $Names) {
  Show-Status
  Write-Host "入れるとき： .\scripts\secrets.ps1 -Missing  （まだの鍵だけ）"
  Write-Host "            .\scripts\secrets.ps1 鍵の名前    （1つだけ入れ直す）"
  exit 0
}

$targets = @()
if ($All) { $targets = @($secrets.Keys) }
elseif ($Missing) { $have = Get-Existing; $targets = @($secrets.Keys | Where-Object { $have -notcontains $_ }) }
else {
  foreach ($n in $Names) {
    if (-not $secrets.Contains($n)) { Write-Host "知らない名前です：$n"; exit 1 }
  }
  $targets = $Names
}
foreach ($n in $targets) { Set-One $n }
Show-Status
Write-Host "Worker に入れる鍵を変えたときは、GitHub の Actions で deploy-worker を実行すると反映されます。"
