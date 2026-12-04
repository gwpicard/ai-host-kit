# Experimental company sign-in

Google Workspace and Microsoft Entra remain experimental and unverified
against real company directories in this release. The supported private route
uses invited email. This procedure prepares a company integration for its own
member and outside-account trial. A local registration-export check cannot
establish that people can sign in.

Use the staff directory selected in the tool's handover. The person who administers the company directory registers the web application. Give them the tool name, its HTTPS origin and the exact callback path in `sign_in.staff.redirect_path`. Check that this path agrees with the selected provider in `sign_in.host_setup.callbacks`. The client ID identifies the registration. The client secret belongs in the protected host settings supplied to the web process.

## Google Workspace

1. In the company's Google Cloud project, open Google Auth Platform. Under Branding, enter the tool name, support email and developer contact. Under Audience, choose Internal for staff in this Workspace organisation. Internal requires an organisation-owned project.
2. Under Clients, create a Web application. Add the tool's origin followed by its callback path to Authorised redirect URIs. Save the client ID and store the client secret securely. Download the web client JSON into a private folder outside the tool repository.
3. Set `STAFF_PROVIDER` to `google`, `STAFF_ISSUER` to `https://accounts.google.com` and `GOOGLE_WORKSPACE_DOMAIN` to the intended Workspace domain in lower case. The application must verify the signed ID token's hosted-domain claim and verified email. Confirm the domain with the Workspace administrator. [Google OpenID Connect guide](https://developers.google.com/identity/openid-connect/openid-connect)

## Microsoft Entra

1. In the intended company directory, open App registrations and choose New registration. Select accounts in this organisational directory only. Set the Web redirect URI to the tool's exact HTTPS callback. Record the Application (client) ID and Directory (tenant) ID from Overview.
2. Under Token configuration, add the optional `acct` claim for ID tokens. Under Certificates & secrets, create the application credential and put its value in the protected web settings. Record its expiry with the person who will renew it. Download the Microsoft Graph format application manifest from Manifest.
3. Set `STAFF_PROVIDER` to `microsoft`, `MICROSOFT_TENANT_ID` to the company's tenant UUID in lower case and `STAFF_ISSUER` to `https://login.microsoftonline.com/<tenant-uuid>/v2.0`. The application must check the verified tenant and require numeric `acct` equal to zero for a member. [Microsoft application manifest](https://learn.microsoft.com/entra/identity-platform/reference-microsoft-graph-app-manifest) and [optional claims](https://learn.microsoft.com/entra/identity-platform/optional-claims-reference)

## Check the registration

Set the export's permissions to `0600`. Use the intended client ID from the app's host settings. In the Host Kit Python environment run the following command with the actual origin, ID and file paths.

```sh
python3 <go-live-skill>/scripts/directory_registration.py \
  --handover hosting/handover.json --origin <https-origin> \
  --client-id <intended-client-id> --export <private-registration-file>
```

The check compares the export locally and reports the number of registered web callbacks. Review any extra callbacks in the console. For Entra it also checks the single-tenant audience and the requested member claim. The export can be stale and cannot confirm the Workspace audience, actual tenant, mounted secret or a user's access. Verify those in the console and on the deployed tool. Use one staff account and one uninvited outside account in separate browser sessions. Record which account type could open the protected page, the refusal for the outside account and the deployed commit. Keep passwords, tokens, personal addresses and the client export outside the evidence.
