<?php
/**
 * Outbound mail check for the migration (run via maintenance/run.php).
 *
 * Default: open an SMTP session with the wiki's own $wgSMTP settings (EHLO, STARTTLS, AUTH)
 * and close it again without sending anything. Prints SMTP_AUTH_OK on success.
 * With --to=<address>: also send one real test mail through MediaWiki's UserMailer
 * (the same path password resets and notifications use). Prints MAIL_SENT on success.
 */

use MediaWiki\Mail\MailAddress;
use MediaWiki\Mail\UserMailer;
use MediaWiki\Maintenance\Maintenance;
use Symfony\Component\Mailer\Transport\Smtp\EsmtpTransport;

require_once getenv( 'MW_INSTALL_PATH' ) . '/maintenance/Maintenance.php';

class SmtpCheck extends Maintenance {
	public function __construct() {
		parent::__construct();
		$this->addDescription( 'Check outbound SMTP using $wgSMTP; optionally send a test mail' );
		$this->addOption( 'to', 'Also send a real test mail to this address', false, true );
	}

	public function execute() {
		$config = $this->getConfig();
		$smtp = $config->get( 'SMTP' );
		if ( !is_array( $smtp ) ) {
			$this->fatalError( 'SMTP_NOT_CONFIGURED' );
		}

		// Same mapping as MediaWiki\Mail\UserMailer::getSmtpTransport()
		$host = $smtp['host'] ?? 'localhost';
		$tls = false;
		if ( preg_match( '!^(?:tls|ssl)://(.+)$!', $host, $m ) ) {
			$tls = true;
			$host = $m[1];
		}
		$transport = new EsmtpTransport( $host, (int)( $smtp['port'] ?? 25 ), $tls );
		if ( !empty( $smtp['localhost'] ) ) {
			$transport->setLocalDomain( $smtp['localhost'] );
		}
		if ( !empty( $smtp['auth'] ) ) {
			$transport->setUsername( $smtp['username'] ?? '' );
			$transport->setPassword( $smtp['password'] ?? '' );
		}
		try {
			$transport->start();
			$transport->stop();
		} catch ( Throwable $e ) {
			$this->fatalError( 'SMTP_FAIL ' . get_class( $e ) . ': ' . $e->getMessage() );
		}
		$this->output( "SMTP_AUTH_OK $host:" . ( $smtp['port'] ?? 25 ) . "\n" );

		$to = $this->getOption( 'to' );
		if ( $to ) {
			$status = UserMailer::send(
				new MailAddress( $to ),
				new MailAddress( $config->get( 'PasswordSender' ), $config->get( 'Sitename' ) ),
				'hamradio.lt migration test',
				"Test from the new AlmaLinux 9 host.\nIf you got this, wiki mail works.\n"
			);
			if ( !$status->isOK() ) {
				$this->fatalError( 'MAIL_FAIL ' . $status->getWikiText() );
			}
			$this->output( "MAIL_SENT $to\n" );
		}
	}
}

$maintClass = SmtpCheck::class;
require_once RUN_MAINTENANCE_IF_MAIN;
