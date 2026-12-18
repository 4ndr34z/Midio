#Requires -Version 5.1
<#
.SYNOPSIS
    Midio - Forhandskonfigurasjon og sikker Zero-Touch SD-kort-skriving for Windows 10 / 11.

.DESCRIPTION
    Setter opp et 100 % headless ("Zero-Touch") Raspberry Pi SD-kort rett fra Windows:
      - Wi-Fi SSID og passord (konverteres lokalt i minnet til 256-bit WPA-PSK PBKDF2-SHA1 hash)
      - Vertsnavn (standard: midio -> http://midio.local), DHCP eller Statisk IP
      - SSH-bruker med SHA-512 ($6$) kryptert Linux-passord + automatisk lokal SSH-nokkel
      - Midio Admin-PIN og ferske kryptografiske nokler
      - Baker hele Midio + automatisk forstegangs-installasjon rett inn pa SD-kortet
      - 7-LAGS SIKKERHETSSPERRE som fysisk blokkerer systemdisker, NVMe/SATA-disker og
        store eksterne USB-backupdisker (>256 GB), inkludert "Ta ut og sett inn"-detektor.

.EXAMPLE
    .\deploy\pi\prepare_sd_image.ps1

.EXAMPLE
    .\deploy\pi\prepare_sd_image.ps1 -GenerateBootConfigs -ConfigOutDir .\build\sd-boot-configs
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [string]$InputImage = "",

    [switch]$GenerateBootConfigs,

    [string]$ConfigOutDir = "",

    [switch]$FlashOnly,

    [switch]$AllowLargeDrive
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# Bruk eksplisitte Unicode-tegn sa skriptet alltid viser korrekt norsk (ae/oe/aa)
# uavhengig av Windows PowerShell 5.1 ANSI/BOM eller PowerShell 7 UTF-8.
$ae = [char]0x00E6
$oe = [char]0x00F8
$aa = [char]0x00E5
$AE = [char]0x00C6
$OE = [char]0x00D8
$AA = [char]0x00C5
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$MidioRoot = (Resolve-Path (Join-Path $ScriptDir "..\..")).Path
$BuildDir  = Join-Path $MidioRoot "build"
$RaspiosLatestUrl = "https://downloads.raspberrypi.com/raspios_lite_arm64_latest"
$SevenZipStandaloneUrl = "https://www.7-zip.org/a/7zr.exe"

# ==============================================================================
# 1. Administrator-sjekk (kreves kun ved ra skriving til fysisk SD-kort)
# ==============================================================================
function Test-IsAdmin {
    $identity  = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not $GenerateBootConfigs -and -not (Test-IsAdmin)) {
    Write-Host ""
    Write-Host "Skriving til fysisk SD-kort pa Windows krever Administrator-rettigheter." -ForegroundColor Yellow
    $elevAns = Read-Host "Vil du apne dette skriptet pa nytt som Administrator na? [J/n]"
    if ($elevAns -notmatch "^(n|nei)$") {
        $argList = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$($MyInvocation.MyCommand.Definition)`"")
        if ($InputImage)      { $argList += @("-InputImage", "`"$InputImage`"") }
        if ($FlashOnly)       { $argList += "-FlashOnly" }
        if ($AllowLargeDrive) { $argList += "-AllowLargeDrive" }
        Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList $argList
        exit 0
    }
    Write-Host "Avbrutt (bruk -GenerateBootConfigs dersom du kun vil generere oppstartsfiler uten Admin)." -ForegroundColor Red
    exit 1
}

# ==============================================================================
# 2. Hjelpefunksjoner: BOM-fri Unix UTF-8 (LF), WPA-PSK og Linux SHA-512 ($6$)
# ==============================================================================
function Write-LinuxUtf8File {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][AllowEmptyString()][string]$Content
    )
    $parent = Split-Path -Parent $Path
    if ($parent -and -not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $lfContent = $Content.Replace("`r`n", "`n").Replace("`r", "`n")
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllBytes($Path, $utf8NoBom.GetBytes($lfContent))
}

function ConvertTo-JsonEscapedString {
    param([Parameter(Mandatory = $true)][string]$Value)
    $escaped = $Value.Replace('\', '\\').Replace('"', '\"').Replace("`t", '\t').Replace("`n", '\n').Replace("`r", '\r')
    return "`"$escaped`""
}

function ConvertFrom-SecureStringPlain {
    param([Parameter(Mandatory = $true)][System.Security.SecureString]$Secure)
    $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secure)
    try {
        return [System.Runtime.InteropServices.Marshal]::PtrToStringUni($bstr)
    } finally {
        [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
}

function Get-RandomHex {
    param([int]$ByteCount = 32)
    $buf = New-Object byte[] $ByteCount
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($buf) } finally { $rng.Dispose() }
    return ([System.BitConverter]::ToString($buf).Replace("-", "").ToLowerInvariant())
}

function Get-WpaPskHex {
    param(
        [Parameter(Mandatory = $true)][string]$Ssid,
        [Parameter(Mandatory = $true)][string]$Passphrase
    )
    # IEEE 802.11i WPA-PSK: PBKDF2-HMAC-SHA1(passphrase, ssid, 4096, 32 bytes) - identisk med wpa_passphrase
    $ssidBytes = [System.Text.Encoding]::UTF8.GetBytes($Ssid)
    $passBytes = [System.Text.Encoding]::UTF8.GetBytes($Passphrase)
    $pbkdf2 = New-Object System.Security.Cryptography.Rfc2898DeriveBytes($passBytes, $ssidBytes, 4096)
    try {
        $dk = $pbkdf2.GetBytes(32)
        return ([System.BitConverter]::ToString($dk).Replace("-", "").ToLowerInvariant())
    } finally {
        $pbkdf2.Dispose()
        [Array]::Clear($passBytes, 0, $passBytes.Length)
    }
}

function Invoke-Sha512Concat {
    param([object[]]$Chunks)
    $total = 0
    foreach ($c in $Chunks) { $total += ([byte[]]$c).Length }
    $buf = New-Object byte[] $total
    $offset = 0
    foreach ($c in $Chunks) {
        $arr = [byte[]]$c
        if ($arr.Length -gt 0) {
            [System.Buffer]::BlockCopy($arr, 0, $buf, $offset, $arr.Length)
            $offset += $arr.Length
        }
    }
    $sha = [System.Security.Cryptography.SHA512]::Create()
    try {
        $digest = $sha.ComputeHash($buf)
        return ,$digest
    } finally {
        $sha.Dispose()
    }
}

function Get-LinuxSha512Crypt {
    param(
        [Parameter(Mandatory = $true)][string]$Password,
        [string]$Salt = ""
    )
    # Ulrich Drepper SHA-512 crypt ($6$, 5000 runder) - 100 % identisk med 'openssl passwd -6'
    $b64Chars = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    if (-not $Salt) {
        $rnd = New-Object byte[] 16
        $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
        try { $rng.GetBytes($rnd) } finally { $rng.Dispose() }
        $sb = New-Object System.Text.StringBuilder 16
        foreach ($b in $rnd) { [void]$sb.Append($b64Chars[$b % 64]) }
        $Salt = $sb.ToString()
    } elseif ($Salt.Length -gt 16) {
        $Salt = $Salt.Substring(0, 16)
    }

    $key = [System.Text.Encoding]::UTF8.GetBytes($Password)
    $s   = [System.Text.Encoding]::ASCII.GetBytes($Salt)
    $keyLen  = $key.Length
    $saltLen = $s.Length

    try {
        # Digest B
        $b = Invoke-Sha512Concat @($key, $s, $key)

        # Digest A
        $aList = New-Object System.Collections.Generic.List[byte[]]
        $aList.Add($key)
        $aList.Add($s)
        $cnt = $keyLen
        while ($cnt -gt 64) {
            $aList.Add($b)
            $cnt -= 64
        }
        if ($cnt -gt 0) {
            $head = New-Object byte[] $cnt
            [System.Buffer]::BlockCopy($b, 0, $head, 0, $cnt)
            $aList.Add($head)
        }
        $cnt = $keyLen
        while ($cnt -gt 0) {
            if (($cnt -band 1) -ne 0) { $aList.Add($b) } else { $aList.Add($key) }
            $cnt = $cnt -shr 1
        }
        $a = Invoke-Sha512Concat $aList.ToArray()

        # Digest DP -> P
        $dpList = New-Object System.Collections.Generic.List[byte[]]
        for ($i = 0; $i -lt $keyLen; $i++) { $dpList.Add($key) }
        $dp = Invoke-Sha512Concat $dpList.ToArray()
        $p = New-Object byte[] $keyLen
        $pos = 0
        while (($keyLen - $pos) -ge 64) {
            [System.Buffer]::BlockCopy($dp, 0, $p, $pos, 64)
            $pos += 64
        }
        if ($pos -lt $keyLen) {
            [System.Buffer]::BlockCopy($dp, 0, $p, $pos, ($keyLen - $pos))
        }

        # Digest DS -> S
        $dsCount = 16 + [int]$a[0]
        $dsList = New-Object System.Collections.Generic.List[byte[]]
        for ($i = 0; $i -lt $dsCount; $i++) { $dsList.Add($s) }
        $ds = Invoke-Sha512Concat $dsList.ToArray()
        $sBytes = New-Object byte[] $saltLen
        $pos = 0
        while (($saltLen - $pos) -ge 64) {
            [System.Buffer]::BlockCopy($ds, 0, $sBytes, $pos, 64)
            $pos += 64
        }
        if ($pos -lt $saltLen) {
            [System.Buffer]::BlockCopy($ds, 0, $sBytes, $pos, ($saltLen - $pos))
        }

        # 5000 runder
        $c = $a
        $sha = [System.Security.Cryptography.SHA512]::Create()
        try {
            $roundBuf = New-Object byte[] (64 + $saltLen + ($keyLen * 2))
            for ($i = 0; $i -lt 5000; $i++) {
                $off = 0
                if (($i -band 1) -ne 0) {
                    [System.Buffer]::BlockCopy($p, 0, $roundBuf, $off, $keyLen); $off += $keyLen
                } else {
                    [System.Buffer]::BlockCopy($c, 0, $roundBuf, $off, 64); $off += 64
                }
                if (($i % 3) -ne 0) {
                    [System.Buffer]::BlockCopy($sBytes, 0, $roundBuf, $off, $saltLen); $off += $saltLen
                }
                if (($i % 7) -ne 0) {
                    [System.Buffer]::BlockCopy($p, 0, $roundBuf, $off, $keyLen); $off += $keyLen
                }
                if (($i -band 1) -ne 0) {
                    [System.Buffer]::BlockCopy($c, 0, $roundBuf, $off, 64); $off += 64
                } else {
                    [System.Buffer]::BlockCopy($p, 0, $roundBuf, $off, $keyLen); $off += $keyLen
                }
                $c = $sha.ComputeHash($roundBuf, 0, $off)
            }
        } finally {
            $sha.Dispose()
        }

        function Convert-24BitB64([int]$b2, [int]$b1, [int]$b0, [int]$n) {
            $w = ($b2 -shl 16) -bor ($b1 -shl 8) -bor $b0
            $chars = New-Object char[] $n
            for ($k = 0; $k -lt $n; $k++) {
                $chars[$k] = $b64Chars[$w -band 0x3F]
                $w = $w -shr 6
            }
            return (-join $chars)
        }

        $triples = @(
            @(0,21,42), @(22,43,1), @(44,2,23), @(3,24,45),
            @(25,46,4), @(47,5,26), @(6,27,48), @(28,49,7),
            @(50,8,29), @(9,30,51), @(31,52,10), @(53,11,32),
            @(12,33,54), @(34,55,13), @(56,14,35), @(15,36,57),
            @(37,58,16), @(59,17,38), @(18,39,60), @(40,61,19),
            @(62,20,41)
        )
        $outSb = New-Object System.Text.StringBuilder 90
        foreach ($t in $triples) {
            [void]$outSb.Append((Convert-24BitB64 $c[$t[0]] $c[$t[1]] $c[$t[2]] 4))
        }
        [void]$outSb.Append((Convert-24BitB64 0 0 $c[63] 2))
        return "`$6`$$Salt`$$($outSb.ToString())"
    } finally {
        [Array]::Clear($key, 0, $key.Length)
    }
}

function Test-ValidCidr {
    param([string]$Cidr)
    if ($Cidr -notmatch "^(\d{1,3}(?:\.\d{1,3}){3})/(\d{1,2})$") { return $false }
    $ipObj = $null
    if (-not [System.Net.IPAddress]::TryParse($Matches[1], [ref]$ipObj)) { return $false }
    if ($ipObj.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork) { return $false }
    $prefix = [int]$Matches[2]
    return ($prefix -ge 8 -and $prefix -le 30)
}

function Test-ValidIPv4 {
    param([string]$Ip)
    $ipObj = $null
    if (-not [System.Net.IPAddress]::TryParse($Ip, [ref]$ipObj)) { return $false }
    return ($ipObj.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork)
}

# ==============================================================================
# 3. 7-LAGS SIKKERHETSSPERRE MOT SKRIVING TIL FEIL DISK / ENHET PA WINDOWS
# ==============================================================================
function Get-DiskSafetyClassification {
    param(
        [string]$ReferencePath = $MidioRoot,
        [bool]$AllowLarge = $false
    )
    $maxBytes = if ($AllowLarge) { [int64]2048GB } else { [int64]256GB }
    $minBytes = [int64](3.5 * 1GB)

    $sysDriveLetter = ($env:SystemDrive -replace ":", "").Trim().ToUpperInvariant()
    $workDriveLetter = ""
    try {
        $resolvedRef = (Resolve-Path -LiteralPath $ReferencePath -ErrorAction SilentlyContinue)
        if ($resolvedRef) {
            $workDriveLetter = ([System.IO.Path]::GetPathRoot($resolvedRef.Path) -replace "[:\\]", "").Trim().ToUpperInvariant()
        }
    } catch {}

    # Beskyttede GPT-partisjons-GUIDer (EFI System, Microsoft Reserved, Windows Recovery, LDM)
    $protectedGptTypes = @(
        "{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}",
        "{e3c9e316-0b5c-4db8-817d-f92df00215ae}",
        "{de94bba4-06d1-4d40-a16a-bfd50179d6ac}",
        "{5808c8aa-7e8f-42e0-85d2-e1e90434cfb3}"
    )

    $bitlockerLetters = @()
    try {
        $blVols = Get-BitLockerVolume -ErrorAction SilentlyContinue
        if ($blVols) {
            foreach ($bv in $blVols) {
                if ($bv.VolumeStatus -ne "FullyDecrypted" -and $bv.MountPoint) {
                    $bitlockerLetters += ($bv.MountPoint -replace "[:\\]", "").Trim().ToUpperInvariant()
                }
            }
        }
    } catch {}

    $candidates = New-Object System.Collections.Generic.List[object]
    $blocked    = New-Object System.Collections.Generic.List[object]

    $allDisks = @(Get-Disk | Sort-Object -Property Number)
    foreach ($d in $allDisks) {
        $num      = [int]$d.Number
        $sizeB    = [int64]$d.Size
        $sizeGb   = [math]::Round($sizeB / 1GB, 1)
        $bus      = ([string]$d.BusType).Trim().ToUpperInvariant()
        $model    = ([string]$d.FriendlyName).Trim()
        if (-not $model) { $model = "Ukjent kortleser/disk" }
        $serial   = ([string]$d.SerialNumber).Trim()
        $isRo     = [bool]$d.IsReadOnly
        $isSys    = [bool]$d.IsSystem
        $isBoot   = [bool]$d.IsBoot
        $isOff    = [bool]$d.IsOffline

        $parts = @(Get-Partition -DiskNumber $num -ErrorAction SilentlyContinue)
        $driveLetters = New-Object System.Collections.Generic.List[string]
        $volSummaries = New-Object System.Collections.Generic.List[string]
        $hasProtectedGpt = $false

        foreach ($p in $parts) {
            if ($p.GptType -and ($protectedGptTypes -contains $p.GptType.ToLowerInvariant())) {
                $hasProtectedGpt = $true
            }
            $dl = if ($p.DriveLetter) { ([string]$p.DriveLetter).Trim().ToUpperInvariant() } else { "" }
            if ($dl) {
                $driveLetters.Add($dl)
                $vol = Get-Volume -Partition $p -ErrorAction SilentlyContinue
                if ($vol) {
                    $lbl = if ($vol.FileSystemLabel) { $vol.FileSystemLabel } else { "Uten navn" }
                    $fs  = if ($vol.FileSystem) { $vol.FileSystem } else { "RAW" }
                    $volSummaries.Add("${dl}: `"$lbl`" ($fs)")
                } else {
                    $volSummaries.Add("${dl}:")
                }
            }
        }

        $reasons = New-Object System.Collections.Generic.List[string]
        if ($isSys -or $isBoot -or ($driveLetters -contains $sysDriveLetter)) {
            $reasons.Add("Windows System-/Oppstartsdisk (${sysDriveLetter}:)")
        }
        if ($workDriveLetter -and ($driveLetters -contains $workDriveLetter)) {
            $reasons.Add("Inneholder Midio/.img-arbeidsmappe (${workDriveLetter}:)")
        }
        if ($hasProtectedGpt) {
            $reasons.Add("Inneholder EFI / Windows Gjenopprettingspartisjon")
        }
        foreach ($dl in $driveLetters) {
            if ($bitlockerLetters -contains $dl) {
                $reasons.Add("BitLocker-kryptert volum (${dl}:)")
            }
        }
        if ($bus -notin @("SD", "MMC", "USB")) {
            $reasons.Add("Intern/fast buss ($bus)")
        }
        if ($isOff) {
            $reasons.Add("Disk er Offline i Windows")
        }
        if ($sizeB -eq 0) {
            $reasons.Add("Tom kortleser (intet SD-kort satt inn)")
        } elseif ($sizeB -lt $minBytes) {
            $reasons.Add("For liten ($sizeGb GB < 4 GB)")
        } elseif ($sizeB -gt $maxBytes) {
            $reasons.Add("St${oe}rrelsessperre ($sizeGb GB > 256 GB - beskytter ekstern backup-disk)")
        }
        if ($isRo) {
            $reasons.Add("Skrivebeskyttet (fysisk LOCK-bryter p${aa} SD-kortet)")
        }

        $entry = [PSCustomObject]@{
            Number       = $num
            DevicePath   = "\\.\PhysicalDrive$num"
            SizeBytes    = $sizeB
            SizeGB       = $sizeGb
            BusType      = $bus
            Model        = $model
            Serial       = $serial
            DriveLetters = ($driveLetters -join ", ")
            Volumes      = if ($volSummaries.Count -gt 0) { ($volSummaries -join ", ") } else { "Ingen stasjonsbokstav / Linux-partisjoner" }
            Reasons      = ($reasons -join "; ")
        }

        if ($reasons.Count -gt 0) {
            $blocked.Add($entry)
        } else {
            $candidates.Add($entry)
        }
    }

    return [PSCustomObject]@{
        Candidates = $candidates
        Blocked    = $blocked
    }
}

function Select-SafeSdTarget {
    param(
        [Parameter(Mandatory = $true)][string]$ImgPath,
        [bool]$AllowLarge = $false
    )
    $imgSize = (Get-Item -LiteralPath $ImgPath).Length

    while ($true) {
        $scan = Get-DiskSafetyClassification -ReferencePath $ImgPath -AllowLarge $AllowLarge

        Write-Host ""
        Write-Host "------------------------------------------------------------------------------" -ForegroundColor DarkCyan
        Write-Host "  7-LAGS SIKKERHETSSJEKK AV DISKER (WINDOWS)" -ForegroundColor Cyan
        Write-Host "------------------------------------------------------------------------------" -ForegroundColor DarkCyan

        if ($scan.Blocked.Count -gt 0) {
            Write-Host "  Beskyttede disker (automatisk L${AA}ST mot skriving):" -ForegroundColor DarkGray
            foreach ($b in $scan.Blocked) {
                $shortModel = if ($b.Model.Length -gt 26) { $b.Model.Substring(0, 26) } else { $b.Model.PadRight(26) }
                Write-Host ("    [L{0}ST] Disk {1,-2}  {2,6} GB  {3} -> {4}" -f $AA, $b.Number, $b.SizeGB, $shortModel, $b.Reasons) -ForegroundColor DarkGray
            }
            Write-Host ""
        }

        if ($scan.Candidates.Count -eq 0) {
            Write-Host "  Ingen godkjente flyttbare SD-kort (4-256 GB, SD/MMC/USB) funnet akkurat n${aa}." -ForegroundColor Yellow
        } else {
            Write-Host "  Godkjente flyttbare SD-kort som kan velges:" -ForegroundColor Green
            for ($i = 0; $i -lt $scan.Candidates.Count; $i++) {
                $c = $scan.Candidates[$i]
                $snInfo = if ($c.Serial) { " | SN: $($c.Serial)" } else { "" }
                Write-Host ("    [{0}] Disk {1,-2}  {2,6} GB  ({3})  {4}{5}" -f ($i + 1), $c.Number, $c.SizeGB, $c.BusType, $c.Model, $snInfo) -ForegroundColor White
                Write-Host ("        N${aa}v${ae}rende volumer: {0}" -f $c.Volumes) -ForegroundColor Gray
            }
        }

        Write-Host ""
        Write-Host "    [D] Oppdag SD-kort ved ${aa} ta det ut og sette det inn p${aa} nytt (ANBEFALT)" -ForegroundColor Cyan
        Write-Host "    [O] Oppdater listen"
        Write-Host "    [A] Avbryt"
        Write-Host "------------------------------------------------------------------------------" -ForegroundColor DarkCyan

        $choice = (Read-Host "Velg nummer [1..N], [D]eteksjon ved innsetting, [O]ppdater eller [A]vbryt").Trim()
        if (-not $choice -or $choice -match "^[aA]$") {
            return $null
        }
        if ($choice -match "^[oO]$") {
            continue
        }
        if ($choice -match "^[dD]$") {
            Write-Host ""
            [void](Read-Host "  1) TA UT SD-kortet fra PC-en n${aa}, og trykk Enter")
            Start-Sleep -Seconds 1
            Update-HostStorageCache -ErrorAction SilentlyContinue
            $beforeNums = @((Get-DiskSafetyClassification -ReferencePath $ImgPath -AllowLarge $AllowLarge).Candidates | ForEach-Object { $_.Number })

            [void](Read-Host "  2) SETT INN SD-kortet i PC-en igjen n${aa}, vent 2-3 sekunder, og trykk Enter")
            Start-Sleep -Seconds 2
            Update-HostStorageCache -ErrorAction SilentlyContinue
            $afterScan = Get-DiskSafetyClassification -ReferencePath $ImgPath -AllowLarge $AllowLarge

            $newMatches = @()
            for ($idx = 0; $idx -lt $afterScan.Candidates.Count; $idx++) {
                if ($beforeNums -notcontains $afterScan.Candidates[$idx].Number) {
                    $newMatches += ($idx + 1)
                }
            }
            if ($newMatches.Count -ne 1) {
                Write-Host "  -> Fant ikke n${oe}yaktig ett nytt godkjent SD-kort (sjekk at kortet er 4-256 GB og ul${aa}st)." -ForegroundColor Yellow
                continue
            }
            $scan = $afterScan
            $choice = [string]$newMatches[0]
            Write-Host "  -> [NYTT SD-KORT VERIFISERT] Valgte automatisk kandidat [$choice]!" -ForegroundColor Green
        }

        $parsedIdx = 0
        if (-not [int]::TryParse($choice, [ref]$parsedIdx) -or $parsedIdx -lt 1 -or $parsedIdx -gt $scan.Candidates.Count) {
            Write-Host "  -> Ugyldig valg '$choice'." -ForegroundColor Yellow
            continue
        }

        $target = $scan.Candidates[$parsedIdx - 1]
        if ($target.SizeBytes -lt $imgSize) {
            Write-Host "  -> Avbrutt: SD-kortet ($($target.SizeBytes) byte) er mindre enn bildefilen ($imgSize byte)!" -ForegroundColor Red
            continue
        }

        Write-Host ""
        Write-Host "==============================================================================" -ForegroundColor Red
        Write-Host "  BEKREFT SKRIVING TIL SD-KORT (ALT P${AA} KORTET SLETTES PERMANENT)" -ForegroundColor Red
        Write-Host "==============================================================================" -ForegroundColor Red
        Write-Host "  M${aa}lenhet:     Disk $($target.Number) ($($target.DevicePath))"
        Write-Host "  St${oe}rrelse:    $($target.SizeGB) GB ($($target.SizeBytes) byte)"
        Write-Host "  Maskinvare:   $($target.Model)$(if ($target.Serial) { " (SN: $($target.Serial))" })"
        Write-Host "  Volumer n${aa}:   $($target.Volumes)"
        Write-Host "==============================================================================" -ForegroundColor Red

        $expectedPhrase = "SKRIV DISK $($target.Number)"
        $typedPhrase = Read-Host "Skriv n${oe}yaktig '$expectedPhrase' med store bokstaver for ${aa} starte"
        if ($typedPhrase -cne $expectedPhrase) {
            Write-Host "  -> Bekreftelse stemte ikke ('$typedPhrase' != '$expectedPhrase'). Ingen data ble skrevet." -ForegroundColor Yellow
            return $null
        }

        # Lag 6: TOCTOU-revalidering rett for skriving
        $liveDisk = Get-Disk -Number $target.Number -ErrorAction Stop
        if ($liveDisk.IsSystem -or $liveDisk.IsBoot -or
            ([int64]$liveDisk.Size -ne $target.SizeBytes) -or
            (([string]$liveDisk.SerialNumber).Trim() -ne $target.Serial)) {
            throw "KRITISK SIKKERHETSAVBRUDD: Disk $($target.Number) endret maskinvare-ID eller storrelse for skriving!"
        }

        return $target
    }
}

function Write-RawImageToDisk {
    param(
        [Parameter(Mandatory = $true)][string]$ImgPath,
        [Parameter(Mandatory = $true)][object]$TargetDisk
    )
    $diskNum = [int]$TargetDisk.Number

    # Lag 7: 5 sekunders nodbrems-nedtelling
    Write-Host ""
    Write-Host "Starter skriving til Disk $diskNum ($($TargetDisk.Model), $($TargetDisk.SizeGB) GB) om 5 sekunder - trykk Ctrl+C for ${aa} avbryte!" -ForegroundColor Yellow
    for ($s = 5; $s -ge 1; $s--) {
        Write-Host -NoNewline "`r  $s... "
        Start-Sleep -Seconds 1
    }
    Write-Host "`r  Frigj${oe}r eksisterende partisjonsl${aa}ser p${aa} Disk $diskNum...            "

    Set-Disk -Number $diskNum -IsReadOnly $false -ErrorAction SilentlyContinue
    try {
        Clear-Disk -Number $diskNum -RemoveData -RemoveOEM -Confirm:$false -ErrorAction Stop
    } catch {
        # Hvis kortet allerede er helt uinitialisert/tomt, feiler Clear-Disk ufarlig
        if ((Get-Disk -Number $diskNum).PartitionStyle -ne "RAW") {
            throw
        }
    }
    Update-Disk -Number $diskNum -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 600

    $imgInfo = Get-Item -LiteralPath $ImgPath
    $totalBytes = [int64]$imgInfo.Length
    $chunkSize = 4 * 1024 * 1024
    $buffer = New-Object byte[] $chunkSize

    Write-Host "==> Skriver $($imgInfo.Name) ($([math]::Round($totalBytes / 1MB, 0)) MB) til $($TargetDisk.DevicePath) ..." -ForegroundColor Cyan
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $written = [int64]0

    $inStream = New-Object System.IO.FileStream($ImgPath, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::Read, $chunkSize)
    $outStream = $null
    try {
        $outStream = New-Object System.IO.FileStream(
            $TargetDisk.DevicePath,
            [System.IO.FileMode]::Open,
            [System.IO.FileAccess]::ReadWrite,
            [System.IO.FileShare]::ReadWrite,
            $chunkSize,
            [System.IO.FileOptions]::WriteThrough
        )
        while ($true) {
            $read = $inStream.Read($buffer, 0, $chunkSize)
            if ($read -le 0) { break }

            # Windows PhysicalDrive krever sektor-justerte (4096 byte) skriveblokker
            $writeLen = $read
            $rem = $read % 4096
            if ($rem -ne 0) {
                $pad = 4096 - $rem
                [Array]::Clear($buffer, $read, $pad)
                $writeLen = $read + $pad
            }

            $outStream.Write($buffer, 0, $writeLen)
            $written += $read

            $pct = [math]::Min(100.0, ($written * 100.0 / $totalBytes))
            $sec = [math]::Max(0.1, $sw.Elapsed.TotalSeconds)
            $mbps = ($written / 1MB) / $sec
            Write-Progress -Activity "Skriver Midio til Disk $diskNum ($($TargetDisk.Model))" `
                -Status ("{0:N1}% ({1:N0} / {2:N0} MB @ {3:N1} MB/s)" -f $pct, ($written / 1MB), ($totalBytes / 1MB), $mbps) `
                -PercentComplete ([int]$pct)
        }
        $outStream.Flush($true)
    } finally {
        Write-Progress -Activity "Skriver Midio til Disk $diskNum" -Completed
        if ($outStream) { $outStream.Dispose() }
        $inStream.Dispose()
    }
    $sw.Stop()
    Write-Host ("  [OK] R${aa} bildefil skrevet p${aa} {0:N1} sek." -f $sw.Elapsed.TotalSeconds) -ForegroundColor Green
}

# ==============================================================================
# 4. Hent / pakk ut Raspberry Pi OS Lite (64-bit) .img.xz pa Windows
# ==============================================================================
function Expand-XzImage {
    param(
        [Parameter(Mandatory = $true)][string]$XzPath,
        [Parameter(Mandatory = $true)][string]$OutImgPath
    )
    $xzCmd = Get-Command "xz.exe" -ErrorAction SilentlyContinue
    if ($xzCmd) {
        Write-Host "==> Pakker ut .img.xz med xz.exe ..." -ForegroundColor Cyan
        & $xzCmd.Source -d -k -f $XzPath
        $expandedDefault = $XzPath -replace "\.xz$", ""
        if ($expandedDefault -ne $OutImgPath -and (Test-Path -LiteralPath $expandedDefault)) {
            Move-Item -LiteralPath $expandedDefault -Destination $OutImgPath -Force
        }
        return
    }

    $sevenZipPaths = @(
        (Get-Command "7z.exe" -ErrorAction SilentlyContinue | ForEach-Object { $_.Source }),
        (Join-Path $env:ProgramFiles "7-Zip\7z.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "7-Zip\7z.exe"),
        (Join-Path $BuildDir "tools\7zr.exe")
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }

    $extractor = if ($sevenZipPaths) { @($sevenZipPaths)[0] } else { "" }
    if (-not $extractor) {
        Write-Host ""
        Write-Host "Fant ikke 7-Zip eller xz.exe for utpakking av .img.xz." -ForegroundColor Yellow
        $dl7z = Read-Host "Vil du laste ned offisiell frittst${aa}ende 7zr.exe (~600 KB fra 7-zip.org) til build\tools? [J/n]"
        if ($dl7z -match "^(n|nei)$") {
            throw "Installer 7-Zip (winget install 7zip.7zip) eller oppgi en ferdig utpakket .img-fil med -InputImage."
        }
        $toolsDir = Join-Path $BuildDir "tools"
        New-Item -ItemType Directory -Path $toolsDir -Force | Out-Null
        $extractor = Join-Path $toolsDir "7zr.exe"
        $curlBin = if ($env:SystemRoot -and (Test-Path (Join-Path $env:SystemRoot "System32\curl.exe"))) { Join-Path $env:SystemRoot "System32\curl.exe" } else { "curl.exe" }
        & $curlBin -fL --progress-bar $SevenZipStandaloneUrl -o $extractor
        if (-not (Test-Path -LiteralPath $extractor) -or (Get-Item -LiteralPath $extractor).Length -lt 200000) {
            throw "Nedlasting av 7zr.exe feilet."
        }
    }

    $tmpExtractDir = Join-Path $BuildDir "xz-extract-tmp"
    if (Test-Path -LiteralPath $tmpExtractDir) { Remove-Item -LiteralPath $tmpExtractDir -Recurse -Force }
    New-Item -ItemType Directory -Path $tmpExtractDir -Force | Out-Null

    Write-Host "==> Pakker ut Raspberry Pi OS (.img.xz) med $(Split-Path -Leaf $extractor) ..." -ForegroundColor Cyan
    & $extractor x $XzPath "-o$tmpExtractDir" -y | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw "Utpakking av $XzPath feilet (kode $LASTEXITCODE)."
    }
    $extractedImg = Get-ChildItem -LiteralPath $tmpExtractDir -Filter "*.img" | Select-Object -First 1
    if (-not $extractedImg) {
        throw "Fant ingen .img-fil etter utpakking av $XzPath."
    }
    Move-Item -LiteralPath $extractedImg.FullName -Destination $OutImgPath -Force
    Remove-Item -LiteralPath $tmpExtractDir -Recurse -Force -ErrorAction SilentlyContinue
}

function Resolve-BaseImage {
    param([string]$RequestedPath)
    New-Item -ItemType Directory -Path $BuildDir -Force | Out-Null
    $readyRawImg = Join-Path $BuildDir "raspios-lite-arm64.img"
    $cachedXz    = Join-Path $BuildDir "raspios-lite-arm64.img.xz"

    if (-not $RequestedPath) {
        if (Test-Path -LiteralPath $readyRawImg) {
            $ans = Read-Host "Fant tidligere utpakket $readyRawImg. Bruk denne? [J/n]"
            if ($ans -notmatch "^(n|nei)$") { return $readyRawImg }
        }
        if (Test-Path -LiteralPath $cachedXz) {
            $ans = Read-Host "Fant tidligere nedlastet $cachedXz. Bruk denne? [J/n]"
            if ($ans -notmatch "^(n|nei)$") { $RequestedPath = $cachedXz }
        }
    }

    if (-not $RequestedPath) {
        $dlAns = Read-Host "Ingen lokal .img oppgitt. Laste ned offisiell Raspberry Pi OS Lite (64-bit) n${aa}? [J/n]"
        if ($dlAns -match "^(n|nei)$") {
            $RequestedPath = (Read-Host "Oppgi full sti til din lokale .img eller .img.xz-fil").Trim('"')
        } else {
            $RequestedPath = $cachedXz
            Write-Host "==> Laster ned Raspberry Pi OS Lite (64-bit) fra downloads.raspberrypi.com..." -ForegroundColor Cyan
            $curlBin = if ($env:SystemRoot -and (Test-Path (Join-Path $env:SystemRoot "System32\curl.exe"))) { Join-Path $env:SystemRoot "System32\curl.exe" } else { "curl.exe" }
            & $curlBin -fL --progress-bar $RaspiosLatestUrl -o $RequestedPath
            if ($LASTEXITCODE -ne 0) { throw "Nedlasting av Raspberry Pi OS feilet." }
        }
    }

    if (-not (Test-Path -LiteralPath $RequestedPath)) {
        throw "Fant ikke bildefilen '$RequestedPath'."
    }
    if ($RequestedPath.ToLowerInvariant().EndsWith(".xz")) {
        Expand-XzImage -XzPath $RequestedPath -OutImgPath $readyRawImg
        return $readyRawImg
    }
    return (Resolve-Path -LiteralPath $RequestedPath).Path
}

# ==============================================================================
# 5. Flash-Only Hurtigmodus
# ==============================================================================
if ($FlashOnly) {
    $imgToFlash = if ($InputImage) { $InputImage } else { Join-Path $BuildDir "raspios-lite-arm64.img" }
    if (-not (Test-Path -LiteralPath $imgToFlash)) {
        throw "Fant ikke bildefilen '$imgToFlash'. Oppgi sti med -InputImage."
    }
    $selected = Select-SafeSdTarget -ImgPath $imgToFlash -AllowLarge ([bool]$AllowLargeDrive)
    if ($selected) {
        Write-RawImageToDisk -ImgPath $imgToFlash -TargetDisk $selected
        Write-Host "==> Ferdig skrevet!" -ForegroundColor Green
    }
    exit 0
}

# ==============================================================================
# 6. Interaktiv Konfigurasjonsveiviser (Wi-Fi, Nettverk, SSH, Admin-PIN)
# ==============================================================================
Write-Host "==============================================================================" -ForegroundColor Cyan
Write-Host "  Midio (Windows) - Forh${aa}ndskonfigurasjon av Wi-Fi og Zero-Touch SD-kort" -ForegroundColor Cyan
Write-Host "==============================================================================" -ForegroundColor Cyan
Write-Host "  TIPS OM WI-FI P${AA} RASPBERRY PI:" -ForegroundColor Yellow
Write-Host "   - RPi 3 Model B (uten +) og Pi Zero 2 W st${oe}tter KUN 2,4 GHz (Wi-Fi 4) + WPA2!"
Write-Host "   - RPi 3B+, RPi 4 og RPi 5 st${oe}tter b${aa}de 2,4 GHz og 5 GHz (Wi-Fi 5),"
Write-Host "     men IKKE 6 GHz eller ren WPA3-only. Bruk gjerne et SSID med 2,4 GHz + WPA2."
Write-Host "------------------------------------------------------------------------------"

$WifiSsid = ""
while (-not $WifiSsid) {
    $WifiSsid = (Read-Host "Wi-Fi-nettverksnavn (SSID)").Trim()
    if ($WifiSsid.Length -lt 1 -or $WifiSsid.Length -gt 32) {
        Write-Host "  -> SSID m${aa} v${ae}re mellom 1 og 32 tegn." -ForegroundColor Yellow
        $WifiSsid = ""
    }
}

$hiddenAns = Read-Host "Er Wi-Fi-nettverket skjult (hidden SSID)? [j/N]"
$WifiHidden = if ($hiddenAns -match "^(j|ja|y|yes)$") { "true" } else { "false" }

$WifiPskHex = ""
while (-not $WifiPskHex) {
    $wp1 = ConvertFrom-SecureStringPlain (Read-Host "Wi-Fi-passord (8-63 tegn, vises ikke)" -AsSecureString)
    $wp2 = ConvertFrom-SecureStringPlain (Read-Host "Bekreft Wi-Fi-passord                " -AsSecureString)
    if ($wp1 -cne $wp2) {
        Write-Host "  -> Passordene var ikke like. Pr${oe}v igjen." -ForegroundColor Yellow
        continue
    }
    if ($wp1.Length -lt 8 -or $wp1.Length -gt 63) {
        Write-Host "  -> WPA2/WPA3-passord m${aa} v${ae}re mellom 8 og 63 tegn." -ForegroundColor Yellow
        continue
    }
    $WifiPskHex = Get-WpaPskHex -Ssid $WifiSsid -Passphrase $wp1
    $wp1 = $null; $wp2 = $null
}
Write-Host "  [OK] Wi-Fi-passord konvertert til 256-bit WPA-PSK hash." -ForegroundColor Green

try { while ([Console]::KeyAvailable) { [void][Console]::ReadKey($true) } } catch {}

$PiHostname = ""
while (-not $PiHostname) {
    $rawHost = (Read-Host "Vertsnavn p${aa} nettverket (f.eks. kieran -> http://kieran.local) [midio]").Trim().ToLowerInvariant()
    $cleanHost = $rawHost -replace "^https?://", "" -replace "/.*$", "" -replace "\.(local|lan)$", "" -replace "[\s_]+", "-"
    $cleanHost = $cleanHost.Trim("-")
    if (-not $cleanHost) { $cleanHost = "midio" }
    if ($cleanHost -match "^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$") {
        $PiHostname = $cleanHost
    } else {
        Write-Host "  -> Ugyldig vertsnavn '$rawHost'. Bruk kun bokstaver (a-z), tall (0-9) og bindestrek (-), f.eks. 'kieran'." -ForegroundColor Yellow
    }
}
$defaultDisp = $PiHostname.Substring(0, 1).ToUpperInvariant() + $PiHostname.Substring(1)
$rawDisp = (Read-Host "Visningsnavn for AirPlay, Web & TV [$defaultDisp]").Trim() -replace '[`"$\\]', ""
$DisplayDeviceName = if ($rawDisp) { $rawDisp } else { $defaultDisp }
Write-Host "  [OK] Enheten blir tilgjengelig p${aa} http://$PiHostname.local (Visningsnavn: $DisplayDeviceName)." -ForegroundColor Green

$netModeAns = Read-Host "IP-oppsett - bruk automatisk DHCP (anbefalt) eller Statisk IP? [D/s]"
$UseStaticIp = $false
$StaticIpCidr = ""
$StaticGw = ""
$StaticDns = "1.1.1.1,9.9.9.9"

if ($netModeAns -match "^(s|statisk)$") {
    $UseStaticIp = $true
    while ($true) {
        $StaticIpCidr = (Read-Host "Statisk IPv4 med prefiks (f.eks. 192.168.1.50/24)").Trim()
        if (Test-ValidCidr $StaticIpCidr) { break }
        Write-Host "  -> Ugyldig format. Eksempel: 192.168.1.50/24" -ForegroundColor Yellow
    }
    while ($true) {
        $StaticGw = (Read-Host "Ruter / Gateway IPv4 (f.eks. 192.168.1.1)        ").Trim()
        if (Test-ValidIPv4 $StaticGw) { break }
        Write-Host "  -> Ugyldig IPv4-adresse." -ForegroundColor Yellow
    }
    $dnsIn = (Read-Host "DNS-servere kommaseparert [1.1.1.1,9.9.9.9]      ").Replace(" ", "")
    if ($dnsIn) { $StaticDns = $dnsIn }
}

$PiUsername = (Read-Host "Linux/SSH-brukernavn p${aa} Pi-en [pi]").Trim()
if (-not $PiUsername) { $PiUsername = "pi" }
if ($PiUsername -notmatch "^[a-z_][a-z0-9_-]{0,30}$") {
    Write-Host "  -> Ugyldig brukernavn. Bruker 'pi'." -ForegroundColor Yellow
    $PiUsername = "pi"
}

$UserShadowHash = ""
while (-not $UserShadowHash) {
    $up1 = ConvertFrom-SecureStringPlain (Read-Host "SSH-passord for '$PiUsername' (minst 6 tegn, vises ikke)" -AsSecureString)
    $up2 = ConvertFrom-SecureStringPlain (Read-Host "Bekreft SSH-passord                                " -AsSecureString)
    if ($up1 -cne $up2) {
        Write-Host "  -> Passordene var ikke like. Pr${oe}v igjen." -ForegroundColor Yellow
        continue
    }
    if ($up1.Length -lt 6) {
        Write-Host "  -> Passordet m${aa} v${ae}re minst 6 tegn." -ForegroundColor Yellow
        continue
    }
    $UserShadowHash = Get-LinuxSha512Crypt -Password $up1
    $up1 = $null; $up2 = $null
}
Write-Host "  [OK] SSH-brukerpassord kryptert med Linux SHA-512 (`$6`$)." -ForegroundColor Green

$DetectedSshKey = ""
foreach ($cand in @(
    (Join-Path $env:USERPROFILE ".ssh\id_ed25519.pub"),
    (Join-Path $env:USERPROFILE ".ssh\id_rsa.pub")
)) {
    if (Test-Path -LiteralPath $cand) {
        $DetectedSshKey = ((Get-Content -LiteralPath $cand -TotalCount 1) -replace "[\r\n]", "").Trim()
        break
    }
}
$SshPubKey = ""
if ($DetectedSshKey) {
    $keyAns = Read-Host "Legg inn din lokale SSH-n${oe}kkel ($env:USERPROFILE\.ssh\*.pub) for passordfri SSH? [J/n]"
    if ($keyAns -notmatch "^(n|nei)$") { $SshPubKey = $DetectedSshKey }
}

$MidioPin = ""
while (-not $MidioPin) {
    $pin1 = ConvertFrom-SecureStringPlain (Read-Host "Velg Admin-PIN for Midio web-grensesnittet (minst 4 tegn)" -AsSecureString)
    $pin2 = ConvertFrom-SecureStringPlain (Read-Host "Bekreft Midio Admin-PIN                                  " -AsSecureString)
    if ($pin1 -cne $pin2) {
        Write-Host "  -> PIN-kodene var ikke like." -ForegroundColor Yellow
        continue
    }
    if ($pin1.Length -lt 4 -or $pin1.Length -gt 64) {
        Write-Host "  -> PIN m${aa} v${ae}re mellom 4 og 64 tegn." -ForegroundColor Yellow
        continue
    }
    $MidioPin = $pin1
    $pin1 = $null; $pin2 = $null
}

$RawCountry = (Read-Host "Landkode for radiokatalog og Wi-Fi (f.eks. NO, GB, US, AU, CA, SE, DK, DE) [NO]").Trim().ToUpperInvariant()
if (-not $RawCountry) { $RawCountry = "NO" }
if ($RawCountry -eq "UK") { $RawCountry = "GB" }
if ($RawCountry -notmatch "^[A-Z]{2}$") {
    Write-Host "  -> Ugyldig kode, bruker NO." -ForegroundColor Yellow
    $RawCountry = "NO"
}
$MidioCountry = $RawCountry
switch ($MidioCountry) {
    "NO" { $PiTimezone = "Europe/Oslo";       $PiKeymap = "no" }
    "GB" { $PiTimezone = "Europe/London";     $PiKeymap = "gb" }
    "IE" { $PiTimezone = "Europe/Dublin";     $PiKeymap = "gb" }
    "US" { $PiTimezone = "America/New_York";  $PiKeymap = "us" }
    "CA" { $PiTimezone = "America/Toronto";   $PiKeymap = "us" }
    "AU" { $PiTimezone = "Australia/Sydney";  $PiKeymap = "us" }
    "NZ" { $PiTimezone = "Pacific/Auckland";  $PiKeymap = "us" }
    "SE" { $PiTimezone = "Europe/Stockholm";  $PiKeymap = "se" }
    "DK" { $PiTimezone = "Europe/Copenhagen"; $PiKeymap = "dk" }
    "DE" { $PiTimezone = "Europe/Berlin";     $PiKeymap = "de" }
    default { $PiTimezone = "UTC";            $PiKeymap = "us" }
}
Write-Host "  [OK] Land satt til $MidioCountry (tidssone: $PiTimezone)." -ForegroundColor Green

# ==============================================================================
# 7. Generering av Bookworm (custom.toml) og Trixie (cloud-init) filer
# ==============================================================================
function Get-CustomTomlContent {
    $ssidEsc = ConvertTo-JsonEscapedString $WifiSsid
    $hashEsc = ConvertTo-JsonEscapedString $UserShadowHash
    $authLine = if ($SshPubKey) { "authorized_keys = [$(ConvertTo-JsonEscapedString $SshPubKey)]`n" } else { "" }
    return @"
config_version = 1

[system]
hostname = "$PiHostname"

[user]
name = "$PiUsername"
password = $hashEsc
password_encrypted = true

[ssh]
enabled = true
password_authentication = true
$authLine
[wlan]
ssid = $ssidEsc
password = "$WifiPskHex"
password_encrypted = true
hidden = $WifiHidden
country = "$MidioCountry"

[locale]
keymap = "$PiKeymap"
timezone = "$PiTimezone"
"@
}

function Write-CloudInitBundle {
    param(
        [Parameter(Mandatory = $true)][string]$TargetBootDir,
        [bool]$IncludePayloadBootstrap = $false
    )
    $ssidEsc = ConvertTo-JsonEscapedString $WifiSsid
    $hashEsc = ConvertTo-JsonEscapedString $UserShadowHash

    Write-LinuxUtf8File -Path (Join-Path $TargetBootDir "meta-data") -Content @"
instance-id: $PiHostname-01
local-hostname: $PiHostname
"@

    $sshBlock = if ($SshPubKey) {
        "    ssh_authorized_keys:`n      - $(ConvertTo-JsonEscapedString $SshPubKey)`n"
    } else { "" }

    $bootstrapLine = if ($IncludePayloadBootstrap) {
        "  - [ /bin/bash, /boot/firmware/midio-payload/bootstrap-from-boot.sh ]`n"
    } else { "" }

    $userData = @"
#cloud-config
hostname: $PiHostname
manage_etc_hosts: true
timezone: $PiTimezone
enable_ssh: true
ssh_pwauth: true
chpasswd:
  expire: false

users:
  - name: $PiUsername
    passwd: $hashEsc
    lock_passwd: false
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    groups: [adm, dialout, cdrom, audio, video, plugdev, users, netdev, gpio, i2c, spi]
${sshBlock}runcmd:
  - [ timedatectl, set-timezone, $PiTimezone ]
  - [ raspi-config, nonint, do_wifi_country, $MidioCountry ]
  - [ rfkill, unblock, wifi ]
  - [ systemctl, enable, --now, ssh ]
$bootstrapLine
"@
    Write-LinuxUtf8File -Path (Join-Path $TargetBootDir "user-data") -Content $userData

    if ($UseStaticIp) {
        $netCfg = @"
network:
  version: 2
  ethernets:
    eth0:
      dhcp4: true
      optional: true
  wifis:
    wlan0:
      dhcp4: false
      regulatory-domain: "$MidioCountry"
      addresses:
        - $StaticIpCidr
      routes:
        - to: default
          via: $StaticGw
      nameservers:
        addresses: [$StaticDns]
      access-points:
        ${ssidEsc}:
          password: "$WifiPskHex"
          hidden: $WifiHidden
"@
    } else {
        $netCfg = @"
network:
  version: 2
  ethernets:
    eth0:
      dhcp4: true
      optional: true
  wifis:
    wlan0:
      dhcp4: true
      regulatory-domain: "$MidioCountry"
      access-points:
        ${ssidEsc}:
          password: "$WifiPskHex"
          hidden: $WifiHidden
"@
    }
    Write-LinuxUtf8File -Path (Join-Path $TargetBootDir "network-config") -Content $netCfg
}

if ($GenerateBootConfigs) {
    $outRoot = if ($ConfigOutDir) { $ConfigOutDir } else { Join-Path $BuildDir "sd-boot-configs" }
    $bwDir = Join-Path $outRoot "bookworm"
    $txDir = Join-Path $outRoot "trixie-cloud-init"
    New-Item -ItemType Directory -Path $bwDir -Force | Out-Null
    New-Item -ItemType Directory -Path $txDir -Force | Out-Null

    Write-LinuxUtf8File -Path (Join-Path $bwDir "custom.toml") -Content (Get-CustomTomlContent)
    Write-CloudInitBundle -TargetBootDir $txDir -IncludePayloadBootstrap $false
    $MidioPin = $null

    Write-Host ""
    Write-Host "Ferdig! Genererte krypterte oppstartsfiler i: $outRoot" -ForegroundColor Green
    Write-Host "  - For Bookworm SD-kort: kopier bookworm\custom.toml til bootfs-stasjonen."
    Write-Host "  - For Trixie SD-kort:   kopier trixie-cloud-init\* til bootfs-stasjonen."
    exit 0
}

# ==============================================================================
# 8. Klargjor bildefil, velg SD-kort med 7-lags sikkerhetssperre, skriv & injiser
# ==============================================================================
$BaseImgPath = Resolve-BaseImage -RequestedPath $InputImage
$TargetSd = Select-SafeSdTarget -ImgPath $BaseImgPath -AllowLarge ([bool]$AllowLargeDrive)
if (-not $TargetSd) {
    $MidioPin = $null
    Write-Host "Skriving til SD-kort ble avbrutt." -ForegroundColor Yellow
    exit 0
}

Write-RawImageToDisk -ImgPath $BaseImgPath -TargetDisk $TargetSd

Write-Host "==> Monterer FAT32 bootfs-partisjonen for ${aa} legge inn Wi-Fi og Midio Zero-Touch-pakke..." -ForegroundColor Cyan
Update-HostStorageCache -ErrorAction SilentlyContinue
Update-Disk -Number $TargetSd.Number -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2

$bootPart = $null
for ($attempt = 1; $attempt -le 10; $attempt++) {
    $bootPart = Get-Partition -DiskNumber $TargetSd.Number -ErrorAction SilentlyContinue |
        Sort-Object -Property PartitionNumber |
        Select-Object -First 1
    if ($bootPart) { break }
    Update-Disk -Number $TargetSd.Number -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 1
}
if (-not $bootPart) {
    throw "Fant ikke bootfs-partisjonen pa Disk $($TargetSd.Number) etter skriving. Ta kortet ut og sett det inn igjen."
}

$assignedTempLetter = $false
if (-not $bootPart.DriveLetter) {
    Add-PartitionAccessPath -DiskNumber $TargetSd.Number -PartitionNumber $bootPart.PartitionNumber -AssignDriveLetter -ErrorAction Stop
    $assignedTempLetter = $true
    Start-Sleep -Seconds 1
    $bootPart = Get-Partition -DiskNumber $TargetSd.Number -PartitionNumber $bootPart.PartitionNumber
}
if (-not $bootPart.DriveLetter) {
    throw "Windows tildelte ikke stasjonsbokstav til bootfs pa Disk $($TargetSd.Number)."
}

$BootRoot = "$($bootPart.DriveLetter):\"
if (-not (Test-Path -LiteralPath (Join-Path $BootRoot "config.txt")) -and -not (Test-Path -LiteralPath (Join-Path $BootRoot "cmdline.txt"))) {
    throw "Sikkerhetsavbrudd: Partisjon $BootRoot inneholder ikke Raspberry Pi config.txt/cmdline.txt!"
}

$IsCloudInitImage = (Test-Path -LiteralPath (Join-Path $BootRoot "user-data")) -or (Test-Path -LiteralPath (Join-Path $BootRoot "network-config"))
$PayloadDir = Join-Path $BootRoot "midio-payload"
New-Item -ItemType Directory -Path $PayloadDir -Force | Out-Null

# Pakk hele Midio-kildekoden til midio-app.tar med Windows sin innebygde bsdtar (System32\tar.exe)
$TarFile = Join-Path $PayloadDir "midio-app.tar"
$SysTar = if ($env:SystemRoot -and (Test-Path (Join-Path $env:SystemRoot "System32\tar.exe"))) {
    Join-Path $env:SystemRoot "System32\tar.exe"
} else {
    "tar.exe"
}
& $SysTar -C $MidioRoot `
    --exclude="./build" `
    --exclude="./node_modules" `
    --exclude="./.git" `
    --exclude="./.env" `
    --exclude="./.venv" `
    --exclude="__pycache__" `
    -cf $TarFile .
if ($LASTEXITCODE -ne 0) {
    throw "Pakking av Midio med tar.exe feilet."
}

$RandSecret = Get-RandomHex -ByteCount 32
$RandDbPass = Get-RandomHex -ByteCount 24

Write-LinuxUtf8File -Path (Join-Path $PayloadDir "midio.env") -Content @"
MIDIO_DEVICE_NAME=$DisplayDeviceName
MIDIO_COUNTRY=$MidioCountry
SECRET_KEY=$RandSecret
POSTGRES_DB=midio
POSTGRES_USER=midio
POSTGRES_PASSWORD=$RandDbPass
MIDIO_ADMIN_PIN=$MidioPin
MIDIO_COOKIE_SECURE=0
MIDIO_HTTP_BIND=0.0.0.0
"@
$MidioPin = $null

Write-LinuxUtf8File -Path (Join-Path $PayloadDir "midio-firstboot-run.sh") -Content @"
#!/usr/bin/env bash
set -euo pipefail
exec >/var/log/midio-firstboot.log 2>&1
echo "[`$(date -Is)] Starter Midio automatisk forstegangs-installasjon..."
/usr/bin/python3 /opt/midio/hostd/hooks/boot_splash_fb0.py --mode=firstboot --title="$DisplayDeviceName" 2>/dev/null || true

for i in {1..90}; do
  if getent hosts deb.debian.org >/dev/null 2>&1 || getent hosts github.com >/dev/null 2>&1; then
    break
  fi
  sleep 2
done

rm -f /boot/firmware/custom.toml /boot/custom.toml

export MIDIO_PI_USER="$PiUsername"
export MIDIO_HOSTNAME="$PiHostname"
export MIDIO_DEVICE_NAME="$DisplayDeviceName"
bash /opt/midio/deploy/pi/setup_pi.sh

systemctl disable midio-firstboot.service || true
touch /var/lib/midio/.firstboot_complete
echo "[`$(date -Is)] Midio forstegangs-installasjon fullfort!"
"@

Write-LinuxUtf8File -Path (Join-Path $PayloadDir "midio-firstboot.service") -Content @"
[Unit]
Description=Midio Unattended First-Boot Provisioning
After=network-online.target cloud-final.service
Wants=network-online.target
ConditionPathExists=!/var/lib/midio/.firstboot_complete

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/midio-firstboot-run.sh
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
"@

Write-LinuxUtf8File -Path (Join-Path $PayloadDir "bootstrap-from-boot.sh") -Content @"
#!/usr/bin/env bash
set -euo pipefail
exec >/var/log/midio-bootstrap.log 2>&1

BOOT_DIR=""
for cand in /boot/firmware /boot; do
  if [[ -d "`${cand}/midio-payload" ]]; then
    BOOT_DIR="`${cand}"
    break
  fi
done

if [[ -n "`${BOOT_DIR}" && -f "`${BOOT_DIR}/cmdline.txt" ]]; then
  sed -i 's| systemd\.run=[^ ]*||g; s| systemd\.run_success_action=[^ ]*||g' "`${BOOT_DIR}/cmdline.txt" || true
fi

if [[ -n "`${BOOT_DIR}" && -f "`${BOOT_DIR}/midio-payload/midio-app.tar" ]]; then
  mkdir -p /opt/midio
  tar -C /opt/midio -xf "`${BOOT_DIR}/midio-payload/midio-app.tar"
  # Normaliser eventuelle Windows CRLF-linjeskift (fra Git for Windows / ZIP-nedlasting) til ren Unix LF
  find /opt/midio -type f \( -name "*.sh" -o -name "*.py" -o -name "*.conf" -o -name "*.sql" -o -name "*.yml" -o -name "Dockerfile" \) -exec sed -i 's/\r$//' {} + 2>/dev/null || true
  chmod +x /opt/midio/deploy/pi/*.sh /opt/midio/hostd/hooks/*.py 2>/dev/null || true
  if [[ -f "`${BOOT_DIR}/midio-payload/midio.env" ]]; then
    mv -f "`${BOOT_DIR}/midio-payload/midio.env" /opt/midio/.env
    chmod 600 /opt/midio/.env
  fi
  cp -f "`${BOOT_DIR}/midio-payload/midio-firstboot-run.sh" /usr/local/sbin/midio-firstboot-run.sh
  chmod 750 /usr/local/sbin/midio-firstboot-run.sh
  cp -f "`${BOOT_DIR}/midio-payload/midio-firstboot.service" /etc/systemd/system/midio-firstboot.service
  cat >/etc/systemd/system/midio-bootsplash.service <<'BSEOF'
[Unit]
Description=Midio HDMI Framebuffer Boot Splash
DefaultDependencies=no
After=local-fs.target systemd-udevd.service
Before=getty@tty1.service eph0-boot-splash.service eph0-room-signage.service midio-hostd.service
ConditionPathExists=/dev/fb0
ConditionPathExists=!/etc/systemd/system/eph0-boot-splash.service

[Service]
Type=oneshot
User=root
ExecStart=/usr/bin/python3 /opt/midio/hostd/hooks/boot_splash_fb0.py --mode=boot --title="$DisplayDeviceName"
RemainAfterExit=yes

[Install]
WantedBy=sysinit.target multi-user.target
BSEOF
  rm -rf "`${BOOT_DIR}/midio-payload"
  sync
fi

systemctl daemon-reload
systemctl enable midio-bootsplash.service 2>/dev/null || true
/usr/bin/python3 /opt/midio/hostd/hooks/boot_splash_fb0.py --mode=firstboot --title="$DisplayDeviceName" 2>/dev/null || true
systemctl enable ssh.service 2>/dev/null || systemctl enable ssh 2>/dev/null || true
systemctl start ssh.service 2>/dev/null || systemctl start ssh 2>/dev/null || true
systemctl enable midio-firstboot.service || true
systemctl start --no-block midio-firstboot.service || true
"@

Write-LinuxUtf8File -Path (Join-Path $BootRoot "ssh") -Content ""

# Stille kjerneoppstart (skjul firmware-regnbue og konsolltekst pa HDMI-TV)
$cfgTxtPath = Join-Path $BootRoot "config.txt"
if (Test-Path -LiteralPath $cfgTxtPath) {
    $cfgRaw = [System.IO.File]::ReadAllText($cfgTxtPath)
    if ($cfgRaw -notmatch "disable_splash=1") {
        $sep = if ($cfgRaw.EndsWith("`n")) { "" } else { "`n" }
        Write-LinuxUtf8File -Path $cfgTxtPath -Content "$cfgRaw$sep`n# Midio stille oppstart`ndisable_splash=1`n"
    }
}
$cmdTxtPath = Join-Path $BootRoot "cmdline.txt"
if (Test-Path -LiteralPath $cmdTxtPath) {
    $cmdRaw = ([System.IO.File]::ReadAllText($cmdTxtPath) -replace "[\r\n]+", " ").Trim()
    if ($cmdRaw -match "root=") {
        $cmdRaw = $cmdRaw -replace "\bconsole=tty1\b", "console=tty3"
        foreach ($fl in @("quiet", "loglevel=3", "systemd.show_status=false", "logo.nologo", "vt.global_cursor_default=0")) {
            $flKey = ($fl -split "=")[0]
            if ($cmdRaw -notmatch "(^|\s)$([regex]::Escape($flKey))(=|\s|$)") {
                $cmdRaw = "$cmdRaw $fl"
            }
        }
        Write-LinuxUtf8File -Path $cmdTxtPath -Content "$cmdRaw`n"
    }
}

if ($IsCloudInitImage) {
    Write-Host "  -> Detektert Raspberry Pi OS med cloud-init (Trixie/nyere). Skriver user-data & network-config..." -ForegroundColor Green
    Write-CloudInitBundle -TargetBootDir $BootRoot -IncludePayloadBootstrap $true
} else {
    Write-Host "  -> Detektert Raspberry Pi OS Bookworm. Skriver custom.toml + engangs-oppstartskrok..." -ForegroundColor Green
    Write-LinuxUtf8File -Path (Join-Path $BootRoot "custom.toml") -Content (Get-CustomTomlContent)
    $cmdPath = Join-Path $BootRoot "cmdline.txt"
    if (Test-Path -LiteralPath $cmdPath) {
        $origCmd = ([System.IO.File]::ReadAllText($cmdPath) -replace "[\r\n]+", " ").Trim()
        if ($origCmd -notmatch "systemd\.run=") {
            Write-LinuxUtf8File -Path $cmdPath -Content "$origCmd systemd.run=/boot/firmware/midio-payload/bootstrap-from-boot.sh systemd.run_success_action=none`n"
        }
    }
}

Write-VolumeCache -DriveLetter $bootPart.DriveLetter -ErrorAction SilentlyContinue
if ($assignedTempLetter) {
    Remove-PartitionAccessPath -DiskNumber $TargetSd.Number -PartitionNumber $bootPart.PartitionNumber -AccessPath "$($bootPart.DriveLetter):\" -ErrorAction SilentlyContinue
}

Write-Host ""
Write-Host "==============================================================================" -ForegroundColor Green
Write-Host "  FERDIG! SD-kortet (Disk $($TargetSd.Number)) er 100 % klart til bruk!" -ForegroundColor Green
Write-Host "==============================================================================" -ForegroundColor Green
Write-Host "  Innbakt konfigurasjon:"
Write-Host "    - Wi-Fi SSID:       $WifiSsid (256-bit WPA-PSK, landskode $MidioCountry)"
Write-Host "    - IP-modus:         $(if ($UseStaticIp) { "Statisk ($StaticIpCidr)" } else { "DHCP" })"
Write-Host "    - Adresse p${aa} LAN:   http://$PiHostname.local  (og https://$PiHostname.local/#tv)"
Write-Host "    - AirPlay/Spotify:  $DisplayDeviceName"
Write-Host "    - SSH-innlogging:   ssh $PiUsername@$PiHostname.local"
Write-Host "    - Auto-install:     Midio pakkes ut til /opt/midio og settes opp automatisk ved f${oe}rste oppstart!"
Write-Host ""
Write-Host "  Sett SD-kortet i Raspberry Pi-en og koble til str${oe}m (f${oe}rste oppstart tar ca. 6-12 min)." -ForegroundColor Cyan
