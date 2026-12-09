<?php
// Test harness: what WordPress does when you click Templates > Import Templates.
$_SERVER['HTTP_HOST'] = 'localhost:8090';
require __DIR__ . '/site/wp-load.php';
wp_set_current_user(1);
// Test-only: WordPress refuses to download from 127.0.0.1; on real hosting the converter is a public https site.
add_filter('http_request_host_is_external', '__return_true'); add_filter('http_allowed_safe_ports', fn($p) => array_merge($p, [8002]));
$file = __DIR__ . '/zip/templates/index.json';
$r = \Elementor\Plugin::$instance->templates_manager->import_template(['fileData' => base64_encode(file_get_contents($file)), 'fileName' => 'index.json']);
if (is_wp_error($r)) { echo "IMPORT ERROR: ", $r->get_error_message(), "\n"; exit(1); }
$tid = $r[0]['template_id'] ?? null; echo "template id: $tid  title: ", get_the_title($tid), "\n";
$data = get_post_meta($tid, '_elementor_data', true);
preg_match_all('#"url":"([^"]+)"#', $data, $m); $urls = array_unique(array_map('stripslashes', $m[1]));
$local = array_filter($urls, fn($u) => str_contains($u, '/wp-content/uploads/'));
$left = array_filter($urls, fn($u) => str_contains($u, '127.0.0.1:8002'));
echo "image urls: ", count($urls), "  now in Media Library: ", count($local), "  still remote: ", count($left), "\n";
echo "attachments: ", count(get_posts(['post_type' => 'attachment', 'numberposts' => -1])), "\n";
foreach (array_slice($left, 0, 5) as $u) echo "  remote: $u\n";
// a page built from the template, as "Insert template" does
$page = wp_insert_post(['post_title' => 'IGM Home', 'post_type' => 'page', 'post_status' => 'publish']);
update_post_meta($page, '_elementor_edit_mode', 'builder'); update_post_meta($page, '_elementor_template_type', 'wp-page');
update_post_meta($page, '_wp_page_template', 'elementor_canvas');
update_post_meta($page, '_elementor_data', wp_slash($data)); update_post_meta($page, '_elementor_version', ELEMENTOR_VERSION);
\Elementor\Plugin::$instance->files_manager->clear_cache();
echo "page: ", get_permalink($page), "\n";
