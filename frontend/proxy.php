<?php
header("Access-Control-Allow-Origin: *");
header("Access-Control-Allow-Methods: GET, POST, OPTIONS");
header("Access-Control-Allow-Headers: Content-Type, Authorization, X-OMA-Client, X-OMA-User, X-OMA-Token, X-OMA-Role, X-OMA-Subject, Range");
header("Access-Control-Expose-Headers: Content-Range, Accept-Ranges, Content-Disposition, X-Package-SHA256, X-Payload-SHA256, X-OMA-Audio-Kind, X-OMA-Original-Bytes, X-OMA-Historical-Archive");

if ($_SERVER['REQUEST_METHOD'] === 'OPTIONS') {
    http_response_code(204);
    exit;
}

if (!in_array($_SERVER['REQUEST_METHOD'], array('GET', 'POST'), true)) {
    http_response_code(405);
    header("Content-Type: application/json; charset=utf-8");
    echo json_encode(array("error" => "Method not allowed", "code" => "METHOD_NOT_ALLOWED"));
    exit;
}

$endpoint = isset($_GET['__ep']) ? (string)$_GET['__ep'] : '/api/overview';

// Strict anti-SSRF / anti-path-traversal validation: must target /api/... cleanly
if (
    strpos($endpoint, '/api/') !== 0 ||
    strpos($endpoint, '..') !== false ||
    strpos($endpoint, '//') !== false ||
    preg_match('/[\r\n\0]/', $endpoint) ||
    !preg_match('#^/api/[A-Za-z0-9_./-]+(\?[A-Za-z0-9_=&.%+-]*)?$#', $endpoint)
) {
    http_response_code(400);
    header("Content-Type: application/json; charset=utf-8");
    echo json_encode(array("error" => "Invalid API endpoint path.", "code" => "INVALID_PROXY_ENDPOINT"));
    exit;
}

$params = $_GET;
unset($params['__ep']);
$qs = http_build_query($params);
$upstream_base = "https://brody.taila67f13.ts.net";
$target = $upstream_base . $endpoint . ($qs ? (strpos($endpoint, '?') !== false ? '&' : '?') . $qs : '');

// Disable PHP output buffering so large binary/Range responses stream directly with O(chunk) RAM
while (ob_get_level() > 0) {
    ob_end_clean();
}

$ch = curl_init($target);
curl_setopt($ch, CURLOPT_RETURNTRANSFER, false);
curl_setopt($ch, CURLOPT_FOLLOWLOCATION, false);
curl_setopt($ch, CURLOPT_CONNECTTIMEOUT, 15);
curl_setopt($ch, CURLOPT_TIMEOUT, 300);
curl_setopt($ch, CURLOPT_SSL_VERIFYPEER, true);
curl_setopt($ch, CURLOPT_SSL_VERIFYHOST, 2);

$headers = array();
if (isset($_SERVER['HTTP_AUTHORIZATION'])) {
    $headers[] = 'Authorization: ' . $_SERVER['HTTP_AUTHORIZATION'];
} elseif (isset($_SERVER['REDIRECT_HTTP_AUTHORIZATION'])) {
    $headers[] = 'Authorization: ' . $_SERVER['REDIRECT_HTTP_AUTHORIZATION'];
}
if (isset($_SERVER['HTTP_X_OMA_CLIENT'])) {
    $headers[] = 'X-OMA-Client: ' . $_SERVER['HTTP_X_OMA_CLIENT'];
}
if (isset($_SERVER['HTTP_X_OMA_USER'])) {
    $headers[] = 'X-OMA-User: ' . $_SERVER['HTTP_X_OMA_USER'];
}
if (isset($_SERVER['HTTP_X_OMA_SUBJECT'])) {
    $headers[] = 'X-OMA-Subject: ' . $_SERVER['HTTP_X_OMA_SUBJECT'];
}
if (isset($_SERVER['HTTP_X_OMA_TOKEN'])) {
    $headers[] = 'X-OMA-Token: ' . $_SERVER['HTTP_X_OMA_TOKEN'];
    if (!isset($_SERVER['HTTP_AUTHORIZATION']) && !isset($_SERVER['REDIRECT_HTTP_AUTHORIZATION'])) {
        $headers[] = 'Authorization: Bearer ' . $_SERVER['HTTP_X_OMA_TOKEN'];
    }
}
if (isset($_SERVER['HTTP_RANGE'])) {
    $headers[] = 'Range: ' . $_SERVER['HTTP_RANGE'];
}

$uploadStream = null;
if ($_SERVER['REQUEST_METHOD'] === 'POST') {
    $incomingType = '';
    if (!empty($_SERVER['CONTENT_TYPE'])) {
        $incomingType = $_SERVER['CONTENT_TYPE'];
    } elseif (!empty($_SERVER['HTTP_CONTENT_TYPE'])) {
        $incomingType = $_SERVER['HTTP_CONTENT_TYPE'];
    }
    if (!$incomingType) {
        $incomingType = (strpos($endpoint, '/api/media') === 0) ? 'application/octet-stream' : 'application/json';
    }
    $headers[] = 'Content-Type: ' . $incomingType;

    // Stream large media uploads from php://input without buffering full binary in RAM
    $contentLength = isset($_SERVER['CONTENT_LENGTH']) ? (int)$_SERVER['CONTENT_LENGTH'] : -1;
    if (strpos($endpoint, '/api/media') === 0 && $contentLength > 0) {
        $uploadStream = fopen('php://input', 'rb');
        curl_setopt($ch, CURLOPT_POST, true);
        curl_setopt($ch, CURLOPT_INFILESIZE, $contentLength);
        curl_setopt($ch, CURLOPT_READFUNCTION, function ($curl, $fd, $length) use ($uploadStream) {
            $data = fread($uploadStream, $length);
            return ($data === false) ? '' : $data;
        });
        $headers[] = 'Content-Length: ' . $contentLength;
    } else {
        $raw = file_get_contents('php://input');
        curl_setopt($ch, CURLOPT_POST, true);
        curl_setopt($ch, CURLOPT_POSTFIELDS, $raw);
    }
}

if (!empty($headers)) {
    curl_setopt($ch, CURLOPT_HTTPHEADER, $headers);
}

$passthrough = array(
    'content-type',
    'content-length',
    'accept-ranges',
    'content-range',
    'content-disposition',
    'cache-control',
    'x-package-sha256',
    'x-payload-sha256',
    'x-oma-audio-kind',
    'x-oma-original-bytes',
    'x-oma-historical-archive'
);
$upstreamStatus = 0;
$headersForwarded = false;
$sawContentType = false;

curl_setopt($ch, CURLOPT_HEADERFUNCTION, function ($curl, $hdrLine) use ($passthrough, &$upstreamStatus, &$headersForwarded, &$sawContentType) {
    $len = strlen($hdrLine);
    $trimmed = trim($hdrLine);
    if ($trimmed === '') {
        if ($upstreamStatus > 0 && !$headersForwarded) {
            if (!$sawContentType) {
                header("Content-Type: application/json; charset=utf-8");
            }
            $headersForwarded = true;
        }
        return $len;
    }
    if (preg_match('#^HTTP/\S+\s+(\d{3})#', $trimmed, $m)) {
        $upstreamStatus = (int)$m[1];
        http_response_code($upstreamStatus);
        return $len;
    }
    $sep = strpos($trimmed, ':');
    if ($sep !== false) {
        $hName = strtolower(trim(substr($trimmed, 0, $sep)));
        if (in_array($hName, $passthrough, true)) {
            if ($hName === 'content-type') {
                $sawContentType = true;
            }
            header($trimmed);
        }
    }
    return $len;
});

curl_setopt($ch, CURLOPT_WRITEFUNCTION, function ($curl, $chunk) {
    echo $chunk;
    flush();
    return strlen($chunk);
});

$ok = curl_exec($ch);
$code = curl_getinfo($ch, CURLINFO_HTTP_CODE);
curl_close($ch);
if ($uploadStream !== null) {
    fclose($uploadStream);
}

if ($ok === false || ($code === 0 && !$headersForwarded)) {
    if (!headers_sent()) {
        http_response_code(502);
        header("Content-Type: application/json; charset=utf-8");
    }
    echo json_encode(array("error" => "Brody backend unreachable", "code" => "UPSTREAM_UNAVAILABLE"));
    exit;
}
