<?php
/**
 * Plugin Name: Figma to Elementor Forms
 * Description: Sends the forms made by the Figma to Elementor converter to your e-mail. Works with free Elementor.
 * Version: 1.0.0
 * Requires at least: 5.6
 * Requires PHP: 7.4
 * License: GPLv2 or later
 * Text Domain: figma-elementor-forms
 */

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

const F2E_FORMS_MAX_FIELDS = 12;
const F2E_FORMS_MAX_LEN    = 2000;
const F2E_FORMS_PER_HOUR   = 10;   // per visitor (IP address)

/** Where submissions go: Settings > General > "Form submissions e-mail", or the site's admin e-mail. */
function f2e_forms_recipient() {
	$to = get_option( 'f2e_forms_to' );
	if ( ! is_email( $to ) ) {
		$to = get_option( 'admin_email' );
	}
	return apply_filters( 'f2e_forms_recipient', $to );
}

add_action( 'admin_init', function () {
	register_setting( 'general', 'f2e_forms_to', array(
		'type'              => 'string',
		'sanitize_callback' => function ( $v ) {
			$v = sanitize_email( $v );
			return is_email( $v ) ? $v : '';
		},
		'default'           => '',
	) );
	add_settings_field( 'f2e_forms_to', __( 'Form submissions e-mail', 'figma-elementor-forms' ), function () {
		printf(
			'<input name="f2e_forms_to" type="email" id="f2e_forms_to" value="%s" class="regular-text" placeholder="%s"><p class="description">%s</p>',
			esc_attr( get_option( 'f2e_forms_to' ) ),
			esc_attr( get_option( 'admin_email' ) ),
			esc_html__( 'Forms made by the Figma to Elementor converter are sent here. Empty = the administration e-mail.', 'figma-elementor-forms' )
		);
	}, 'general' );
} );

function f2e_forms_error( $code, $message, $status ) {
	return new WP_REST_Response( array( 'ok' => false, 'code' => $code, 'message' => $message ), $status );
}

add_action( 'rest_api_init', function () {
	register_rest_route( 'f2e/v1', '/form', array(
		'methods'             => 'POST',
		'permission_callback' => '__return_true',   // a public contact form; checked and rate-limited below
		'callback'            => 'f2e_forms_submit',
	) );
} );

function f2e_forms_submit( WP_REST_Request $req ) {
	$body = $req->get_json_params();
	if ( ! is_array( $body ) ) {
		return f2e_forms_error( 'f2e_bad_request', __( 'Sorry, please try again.', 'figma-elementor-forms' ), 400 );
	}

	// Bots: the hidden "website" box is filled in, or the form was sent within 2 seconds of the page opening.
	// They get a normal-looking answer, but nothing is sent.
	if ( ! empty( $body['hp'] ) || ( isset( $body['t'] ) && (int) $body['t'] < 2000 ) ) {
		return new WP_REST_Response( array( 'ok' => true ), 200 );
	}

	$ip  = isset( $_SERVER['REMOTE_ADDR'] ) ? sanitize_text_field( wp_unslash( $_SERVER['REMOTE_ADDR'] ) ) : '';
	$key = 'f2e_forms_' . md5( $ip );
	$n   = (int) get_transient( $key );
	if ( $n >= F2E_FORMS_PER_HOUR ) {
		return f2e_forms_error( 'f2e_too_many', __( 'Too many messages. Please try later.', 'figma-elementor-forms' ), 429 );
	}

	$fields = isset( $body['fields'] ) && is_array( $body['fields'] ) ? array_slice( $body['fields'], 0, F2E_FORMS_MAX_FIELDS, true ) : array();
	$lines  = array();
	$reply  = '';
	$filled = 0;
	foreach ( $fields as $label => $value ) {
		if ( ! is_string( $label ) || ! is_scalar( $value ) ) {
			continue;
		}
		$label = mb_substr( sanitize_text_field( $label ), 0, 60 );
		$value = mb_substr( sanitize_textarea_field( (string) $value ), 0, F2E_FORMS_MAX_LEN );
		if ( '' === $label ) {
			continue;
		}
		if ( '' !== $value ) {
			$filled++;
		}
		if ( preg_match( '/e-?mail/i', $label ) && '' !== $value ) {
			if ( ! is_email( $value ) ) {
				return f2e_forms_error( 'f2e_bad_email', __( 'Please enter a valid email address.', 'figma-elementor-forms' ), 400 );
			}
			$reply = $value;
		}
		$lines[] = $label . ': ' . ( '' === $value ? '-' : $value );
	}
	if ( ! $filled ) {
		return f2e_forms_error( 'f2e_empty', __( 'Please fill in the form.', 'figma-elementor-forms' ), 400 );
	}

	$page = isset( $body['page'] ) ? esc_url_raw( (string) $body['page'] ) : '';
	if ( $page && wp_parse_url( $page, PHP_URL_HOST ) !== wp_parse_url( home_url(), PHP_URL_HOST ) ) {
		$page = '';   // only links to this site go into the e-mail
	}
	$site    = wp_specialchars_decode( get_bloginfo( 'name' ), ENT_QUOTES );
	$subject = sprintf( __( 'New form submission - %s', 'figma-elementor-forms' ), $site );
	$message = implode( "\n", $lines ) . "\n\n" . ( $page ? __( 'Page:', 'figma-elementor-forms' ) . ' ' . $page . "\n" : '' )
		. __( 'Sent:', 'figma-elementor-forms' ) . ' ' . wp_date( 'Y-m-d H:i' ) . "\n";
	$headers = array( 'Content-Type: text/plain; charset=UTF-8' );
	if ( $reply ) {
		$headers[] = 'Reply-To: ' . $reply;   // is_email() rejects line breaks, so no header injection
	}

	set_transient( $key, $n + 1, HOUR_IN_SECONDS );
	$sent = wp_mail( f2e_forms_recipient(), $subject, $message, $headers );
	do_action( 'f2e_forms_submitted', $fields, $sent );
	if ( ! $sent ) {
		return f2e_forms_error( 'f2e_mail_failed', __( 'Sorry, it could not be sent. Please try later.', 'figma-elementor-forms' ), 500 );
	}
	return new WP_REST_Response( array( 'ok' => true ), 200 );
}
