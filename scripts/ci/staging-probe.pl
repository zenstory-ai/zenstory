# Runs with Perl and psql inside the temporary staging Railway sandbox.
use strict;
use warnings;
use HTTP::Tiny;
use JSON::PP qw(decode_json encode_json);
use MIME::Base64 qw(decode_base64 encode_base64);

my $pool_name = 'zenstory-staging-pool';
my $pool_path = "/work_pools/$pool_name";
my $receipt_name = 'zenstory_staging_window';
my $receipt_path = "/variables/name/$receipt_name";
my $prefect_url = 'http://staging-prefect-server.railway.internal:4200/api';
my $uuid = qr/\A[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\z/;
my $timestamp = qr/\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)\z/;
my $integer = qr/\A[0-9]+\z/;

sub fail {
    die "Staging probe: $_[0]\n";
}

sub json {
    my ($content) = @_;
    my $body = eval { decode_json($content) };
    fail('invalid JSON') if $@;
    return $body;
}

sub prefect_client {
    fail('unexpected Prefect origin') unless ($ENV{PREFECT_API_URL} // '') eq $prefect_url;
    my $auth = $ENV{PREFECT_API_AUTH_STRING} // '';
    fail('missing Prefect credentials') unless $auth =~ /\A[^:\r\n]+:[^\r\n]+\z/;

    return HTTP::Tiny->new(
        timeout => 5,
        max_redirect => 0,
        proxy => undef,
        http_proxy => undef,
        https_proxy => undef,
        default_headers => {
            authorization => 'Basic ' . encode_base64($auth, ''),
            'content-type' => 'application/json',
        },
    );
}

sub request {
    my ($client, $method, $path, $body) = @_;
    my $options = defined($body) ? { content => encode_json($body) } : {};
    return $client->request($method, "$prefect_url$path", $options);
}

sub require_status {
    my ($response, $expected) = @_;
    my $status = $response->{status};
    fail('invalid Prefect response status') unless defined($status) && $status =~ /\A\d{3}\z/;
    fail("unexpected Prefect response status $status") unless $status == $expected;
}

sub read_json {
    my $response = request(@_);
    require_status($response, 200);
    return json($response->{content});
}

sub filter_rows {
    my ($client, $path, $filter) = @_;
    my (@rows, %seen);
    my $page_size = 100;
    for (my $offset = 0; ; $offset += $page_size) {
        my $page = read_json($client, 'POST', $path, {
            %$filter, limit => $page_size, offset => $offset,
        });
        fail('invalid Prefect filter result') unless ref($page) eq 'ARRAY' && @$page <= $page_size;
        for my $row (@$page) {
            fail('invalid or duplicate Prefect identifier')
                unless ref($row) eq 'HASH' && ($row->{id} // '') =~ $uuid && !$seen{$row->{id}}++;
            push @rows, $row;
        }
        return @rows if @$page < $page_size;
    }
}

sub count_jobs {
    my $dsn = $ENV{DB} // '';
    fail('unexpected PostgreSQL origin') unless $dsn =~
        m{\Apostgres(?:ql)?://[^/?#@\s]+\@postgres-yany\.railway\.internal(?::5432)?/[a-zA-Z0-9_.-]+\z};
    local %ENV = %ENV;
    delete @ENV{grep { /\APG/ } keys %ENV};
    $ENV{PGCONNECT_TIMEOUT} = 5;
    $ENV{PGOPTIONS} = '-c default_transaction_read_only=on -c statement_timeout=5000';
    my $sql = <<'SQL';
SELECT count(*)
FROM ingestion_jobs
WHERE status IS NULL OR status NOT IN ('completed', 'completed_with_errors', 'failed');
SQL
    my $pid = open(my $pipe, '-|');
    fail('could not start PostgreSQL probe') unless defined $pid;
    if ($pid == 0) {
        open STDERR, '>', '/dev/null' or exit 1;
        exec 'psql', '-XAtq', '--no-password', '--set=ON_ERROR_STOP=1', "--dbname=$dsn", '--command', $sql;
        exit 1;
    }
    my $count = do { local $/; <$pipe> };
    fail('PostgreSQL job count failed') unless close($pipe);
    fail('invalid PostgreSQL job count') unless defined($count) && $count =~ /\A[0-9]+\n\z/;
    return 0 + $count;
}

sub read_receipt {
    my ($client) = @_;
    my $response = request($client, 'GET', $receipt_path);
    return undef if $response->{status} == 404;
    require_status($response, 200);
    my $body = json($response->{content});
    fail('invalid Prefect window receipt') unless ref($body) eq 'HASH'
        && ($body->{name} // '') eq $receipt_name && ref($body->{value}) eq 'HASH';
    return $body->{value};
}

sub save_receipt {
    my ($client, $encoded) = @_;
    fail('expected a base64 window receipt') unless defined($encoded)
        && length($encoded) <= 6700 && $encoded =~ /\A[A-Za-z0-9+\/]+={0,2}\z/;
    my $receipt = json(decode_base64($encoded));
    fail('expected a window receipt object') unless ref($receipt) eq 'HASH';
    my $response = request($client, 'PATCH', $receipt_path, { value => $receipt });
    if ($response->{status} == 404) {
        require_status(request($client, 'POST', '/variables/', {
            name => $receipt_name,
            value => $receipt,
        }), 201);
    } else {
        require_status($response, 204);
    }
}

sub snapshot {
    my ($client) = @_;
    my $pool = read_json($client, 'GET', $pool_path);
    fail('unexpected Prefect work pool') unless ref($pool) eq 'HASH'
        && ($pool->{name} // '') eq $pool_name && ($pool->{id} // '') =~ $uuid
        && JSON::PP::is_bool($pool->{is_paused});
    my @deployments = filter_rows($client, '/deployments/filter', {
        work_pools => { id => { any_ => [$pool->{id}] } },
    });
    my @workers = filter_rows($client, "$pool_path/workers/filter", {
        workers => { status => { any_ => ['ONLINE'] } },
    });
    my (%heartbeats, $interval);
    for my $worker (@workers) {
        fail('invalid Prefect worker heartbeat') unless ($worker->{status} // '') eq 'ONLINE'
            && ($worker->{work_pool_id} // '') eq $pool->{id}
            && ($worker->{last_heartbeat_time} // '') =~ $timestamp;
        $heartbeats{$worker->{id}} = $worker->{last_heartbeat_time};
        my $seconds = $worker->{heartbeat_interval_seconds} // 30;
        fail('invalid Prefect worker interval') unless $seconds =~ $integer && $seconds > 0;
        $interval = $seconds if !defined($interval) || $seconds > $interval;
    }
    # Include unattached flow runs so a live child flow also blocks staging shutdown.
    my $flows = read_json($client, 'POST', '/flow_runs/count', {
        flow_runs => { state => { type => { not_any_ => [qw(COMPLETED FAILED CANCELLED CRASHED)] } } },
    });
    fail('invalid Prefect flow count') unless defined($flows) && !ref($flows) && $flows =~ $integer;
    return {
        pool => $pool->{id},
        paused => $pool->{is_paused},
        deployments => [sort map { $_->{id} } @deployments],
        workers => \%heartbeats,
        interval => 0 + ($interval // 30),
        flows => 0 + $flows,
        jobs => count_jobs(),
        receipt => read_receipt($client),
    };
}

my ($action, @args) = @ARGV;
fail('unknown action') unless defined($action) && $action =~ /\A(?:snapshot|pause|resume|db|offline|receipt)\z/;
fail('unexpected arguments') unless @args == ($action eq 'receipt' ? 1 : 0);
my $result;
if ($action eq 'db') {
    $result = { jobs => count_jobs() };
} else {
    my $client = prefect_client();
    if ($action eq 'snapshot') {
        $result = snapshot($client);
    } elsif ($action eq 'receipt') {
        save_receipt($client, $args[0]);
        $result = { ok => JSON::PP::true };
    } elsif ($action eq 'offline') {
        # A real HTTP response, even an error, means the peer is still answering.
        my $offline = JSON::PP::true;
        for my $attempt (1 .. 2) {
            sleep 1 if $attempt == 2;
            my $response = request($client, 'GET', '/health');
            if ($response->{status} != 599 || exists($response->{protocol})) {
                $offline = JSON::PP::false;
                last;
            }
        }
        $result = { offline => $offline };
    } else {
        require_status(request($client, 'PATCH', $pool_path, {
            is_paused => $action eq 'pause' ? JSON::PP::true : JSON::PP::false,
        }), 204);
        $result = { ok => JSON::PP::true };
    }
}
print encode_json($result), "\n";
