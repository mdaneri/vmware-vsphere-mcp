// Keep the machine-specific profile outside the plugin cache and source tree.
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');

const directory = process.env.VSPHERE_CONFIG_DIR || path.join(os.homedir(), '.config', 'vmware-vsphere');
const settings = path.join(directory, 'profile.json');
const profile = fs.existsSync(settings) ? JSON.parse(fs.readFileSync(settings, 'utf8').replace(/^\uFEFF/, '')) : {};
const env = {...process.env};
if (profile.caFile && !env.GOVC_TLS_CA_CERTS) env.GOVC_TLS_CA_CERTS = profile.caFile;
if (profile.datacenter && !env.GOVC_DATACENTER) env.GOVC_DATACENTER = profile.datacenter;
const environment = profile.authentication === 'local' ? undefined :
  env.VSPHERE_OP_ENVIRONMENT || profile.onePasswordEnvironment;
let command = 'uv';
let args = ['run', '--locked', '--project', __dirname, path.join(__dirname, 'main.py')];
if (environment && !env.VCENTER_PASSWORD && !env.GOVC_PASSWORD) {
  args = ['run', '--environment', environment, '--', command, ...args];
  command = 'op';
}
const child = spawn(command, args, {env, stdio:'inherit', windowsHide:true});
child.once('error', error => { console.error(error.message); process.exitCode = 1; });
child.once('exit', code => { process.exitCode = code ?? 1; });
