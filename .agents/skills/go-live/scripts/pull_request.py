"""Read the current pull request from the project’s own GitHub repository."""
import json
import re
import subprocess


def output(args):
    return subprocess.run(args,capture_output=True,check=True,text=True,timeout=15).stdout.strip()


def pull_state(root, number):
    if type(number) is not int or number < 1:
        raise ValueError('Select a positive pull request number.')
    origin = output(['git','-C',str(root),'remote','get-url','origin'])
    match = re.fullmatch(r'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)'
                         r'([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+?)(?:\.git)?/?', origin)
    if not match or match[1].split('/')[1] in ('.','..'):
        raise ValueError('The project origin must name a GitHub repository.')
    repo = match[1]
    result = json.loads(output(['gh','pr','view',str(number),'--repo','github.com/'+repo,
                                '--json','id,number,state,headRefOid,headRefName,baseRefName,mergeCommit']))
    if (result['number'] != number or not re.fullmatch(r'[A-Za-z0-9_=-]{1,128}', result['id'])
            or result['state'] not in ('OPEN','MERGED','CLOSED')):
        raise ValueError('Could not identify the pull request.')
    return repo, result
