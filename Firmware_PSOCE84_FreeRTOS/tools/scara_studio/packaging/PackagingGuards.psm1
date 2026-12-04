function Assert-InstallerArtifact {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [string]$ExpectedInstaller
    )

    if (-not (Test-Path -LiteralPath $ExpectedInstaller -PathType Leaf)) {
        throw "ISCC returned success, but the expected installer was not found at $ExpectedInstaller."
    }
}

Export-ModuleMember -Function Assert-InstallerArtifact
