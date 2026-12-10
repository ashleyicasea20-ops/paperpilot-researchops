from app.core.recovery import RecoveryStore, deployment_id


def operation_config(root, project, database='paperpilot_c1_test'):
    identity=deployment_id(root,project)
    return {'name':project,'services':{
        'postgres':{'environment':{'POSTGRES_DB':database}},
        'caddy':{'environment':{'DOMAIN':'research.example.com','ACME_EMAIL':'operator@example.com'}},
        'backend':{'environment':{'PAPERPILOT_DEPLOYMENT_PROJECT':project,'PAPERPILOT_DEPLOYMENT_ID':identity},
                   'volumes':[{'source':str(root/'.runtime/recovery'/project),'target':'/run/paperpilot-recovery','read_only':True}]}},
        'volumes':{n:{'name':project+'_'+n} for n in ('pgdata','private_pdf')}}


def initialized(root, project):
    store=RecoveryStore(root/'.runtime/recovery'/project,project,deployment_id(root,project))
    store.initialize()
    return store
