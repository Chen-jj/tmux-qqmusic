#!/usr/bin/perl
# The plugin is MIT licensed. This loader follows mediaremote-adapter's
# DynaLoader bridge (Copyright (c) 2025 Jonas van den Berg, BSD 3-Clause).
# Use the system Perl: its Apple signature permits MediaRemote access.

use strict;
use warnings;
use DynaLoader;
use File::Spec;

@ARGV == 1 or die "Usage: /usr/bin/perl media_watch.pl FRAMEWORK_PATH\n";
my $framework = File::Spec->catfile($ARGV[0], 'MediaRemoteAdapter');
-f $framework or die "MediaRemoteAdapter not found at $framework\n";
my $handle = DynaLoader::dl_load_file($framework, 0)
    or die "Cannot load $framework: " . DynaLoader::dl_error() . "\n";
my $symbol = DynaLoader::dl_find_symbol($handle, 'qqmusic_watch')
    or die "qqmusic_watch missing in $framework; rebuild the plugin\n";
DynaLoader::dl_install_xsub('main::qqmusic_watch', $symbol);
qqmusic_watch();
