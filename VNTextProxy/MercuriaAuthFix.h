#pragma once

namespace MercuriaAuthFix
{
    // Installs the in-process equivalent of Mercuria_loose_start.exe.
    // The operation is limited to a Mercuria.tpm image whose four original
    // instruction sequences match the known build.
    void Install();
}
