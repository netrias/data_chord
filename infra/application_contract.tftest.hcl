mock_provider "aws" {
  mock_data "aws_partition" {
    defaults = {
      partition = "aws"
    }
  }

  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "084828580051"
      arn        = "arn:aws:sts::084828580051:assumed-role/datachord-deployer/test"
    }
  }

  mock_data "aws_secretsmanager_secret" {
    defaults = {
      arn = "arn:aws:secretsmanager:us-east-2:084828580051:secret:data-chord/qa/netrias-api-key"
    }
  }

  mock_data "aws_availability_zones" {
    defaults = {
      names = ["us-east-2a", "us-east-2b", "us-east-2c"]
    }
  }

  mock_data "aws_subnet" {
    defaults = { vpc_id = "vpc-0123456789abcdef0" }
  }

  mock_data "aws_route_table" {
    defaults = {
      id = "rtb-0123456789abcdef0"
    }
  }

  mock_resource "aws_iam_role" {
    defaults = {
      arn = "arn:aws:iam::084828580051:role/application/data-chord-qa"
    }
  }

  mock_resource "aws_lb" {
    defaults = {
      arn        = "arn:aws:elasticloadbalancing:us-east-2:084828580051:loadbalancer/app/data-chord-qa/0123456789abcdef"
      arn_suffix = "app/data-chord-qa/0123456789abcdef"
      dns_name   = "data-chord-qa.us-east-2.elb.amazonaws.com"
    }
  }

  mock_resource "aws_lb_target_group" {
    defaults = {
      arn        = "arn:aws:elasticloadbalancing:us-east-2:084828580051:targetgroup/data-chord-qa/0123456789abcdef"
      arn_suffix = "targetgroup/data-chord-qa/0123456789abcdef"
    }
  }

  mock_resource "aws_lb_listener" {
    defaults = {
      arn = "arn:aws:elasticloadbalancing:us-east-2:084828580051:listener/app/data-chord-qa/0123456789abcdef/0123456789abcdef"
    }
  }

  mock_resource "aws_cognito_user_pool" {
    defaults = {
      arn = "arn:aws:cognito-idp:us-east-2:084828580051:userpool/us-east-2_012345678"
    }
  }

  mock_resource "aws_acm_certificate" {
    defaults = {
      arn = "arn:aws:acm:us-east-2:084828580051:certificate/00000000-0000-0000-0000-000000000001"
      domain_validation_options = [{
        domain_name           = "data-chord-qa.example.com"
        resource_record_name  = "_validation.data-chord-qa.example.com"
        resource_record_type  = "CNAME"
        resource_record_value = "_validation.acm-validations.aws"
      }]
    }
  }

  mock_resource "aws_ecs_service" {
    defaults = {
      arn = "arn:aws:ecs:us-east-2:084828580051:service/data-chord-qa/data-chord-qa"
    }
  }

  mock_resource "aws_ecr_repository" {
    defaults = {
      repository_url = "084828580051.dkr.ecr.us-east-2.amazonaws.com/data-chord-test"
    }
  }
}

variables {
  expected_account_id           = "084828580051"
  aws_region                    = "us-east-2"
  application_role_boundary_arn = "arn:aws:iam::084828580051:policy/datachord-application-role-boundary"
  application_role_path         = "/application/"

  environment                      = "qa"
  deployment_target                = "bdf"
  hosted_zone_name                 = "example.com"
  domain_label                     = "data-chord-qa"
  image_tag                        = "0123456789abcdef0123456789abcdef01234567"
  programmatic_api_key_secret_name = "data-chord/qa/programmatic-api-key"
}

run "task_role_defaults_to_ecs_only" {
  # Given no local developer role is configured.
  # When the application deployment is planned.
  command = plan

  # Then the task role trusts ECS tasks only.
  assert {
    condition = jsondecode(aws_iam_role.application_task.assume_role_policy) == {
      Version = "2012-10-17"
      Statement = [{
        Effect    = "Allow"
        Principal = { Service = "ecs-tasks.amazonaws.com" }
        Action    = "sts:AssumeRole"
      }]
    }
    error_message = "The default task role must trust ECS tasks only."
  }
}

run "bdf_staging_pins_the_checked_image_and_drops_capabilities" {
  # Given the BDF staging deployment has an approved image digest.
  variables {
    environment  = "staging"
    image_digest = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  }

  # When OpenTofu renders the ECS task.
  command = plan

  # Then the task pulls exactly that digest and drops all Linux capabilities.
  assert {
    condition = (
      endswith(jsondecode(aws_ecs_task_definition.application.container_definitions)[0].image, "@${var.image_digest}") &&
      jsondecode(aws_ecs_task_definition.application.container_definitions)[0].linuxParameters.capabilities.drop == ["ALL"]
    )
    error_message = "BDF staging must pull the approved digest and drop all Linux capabilities."
  }
}

run "bdf_production_retains_its_existing_container_configuration" {
  # Given a BDF production deployment identifies its image by its commit tag.
  variables {
    environment = "prod"
  }

  # When OpenTofu renders the ECS task.
  command = plan

  # Then the task still pulls the commit tag with the existing capability settings.
  assert {
    condition = (
      endswith(jsondecode(aws_ecs_task_definition.application.container_definitions)[0].image, ":${var.image_tag}") &&
      lookup(jsondecode(aws_ecs_task_definition.application.container_definitions)[0], "linuxParameters", null) == null
    )
    error_message = "The staging image gate and capability changes must not alter BDF production."
  }
}

run "staging_task_role_trusts_the_local_developer_role" {
  # Given staging names the private-infrastructure developer role.
  variables {
    environment              = "staging"
    local_developer_role_arn = "arn:aws:iam::084828580051:role/foundation/bdf-datachord-staging-developer"
  }

  # When the application deployment is planned.
  command = plan

  # Then the task role trusts ECS and exactly that role.
  assert {
    condition = jsondecode(aws_iam_role.application_task.assume_role_policy) == {
      Version = "2012-10-17"
      Statement = [
        {
          Effect    = "Allow"
          Principal = { Service = "ecs-tasks.amazonaws.com" }
          Action    = "sts:AssumeRole"
        },
        {
          Sid       = "AllowLocalDeveloperRole"
          Effect    = "Allow"
          Principal = { AWS = "arn:aws:iam::084828580051:role/foundation/bdf-datachord-staging-developer" }
          Action    = "sts:AssumeRole"
        }
      ]
    }
    error_message = "Staging task trust must contain ECS and the local developer role only."
  }

  # Then the execution role still trusts ECS tasks only.
  assert {
    condition = jsondecode(aws_iam_role.application_task_execution.assume_role_policy) == {
      Version = "2012-10-17"
      Statement = [{
        Effect    = "Allow"
        Principal = { Service = "ecs-tasks.amazonaws.com" }
        Action    = "sts:AssumeRole"
      }]
    }
    error_message = "The local developer role must not reach the execution role."
  }
}

run "production_rejects_the_local_developer_role" {
  # Given a direct OpenTofu caller sets the developer role in production.
  variables {
    environment              = "prod"
    local_developer_role_arn = "arn:aws:iam::084828580051:role/foundation/bdf-datachord-staging-developer"
  }

  # When the deployment is planned.
  command = plan

  # Then validation stops the plan at the developer role input.
  expect_failures = [var.local_developer_role_arn]
}

run "local_developer_role_rejects_a_user" {
  # Given staging names an IAM user instead of a role.
  variables {
    environment              = "staging"
    local_developer_role_arn = "arn:aws:iam::084828580051:user/example"
  }

  # When the deployment is planned.
  command = plan

  # Then validation stops the plan at the developer role input.
  expect_failures = [var.local_developer_role_arn]
}

run "application_roles_follow_foundation_guardrails" {
  command = plan

  assert {
    condition = alltrue([
      aws_iam_role.application_task.path == var.application_role_path,
      aws_iam_role.application_task_execution.path == var.application_role_path,
      aws_iam_role.application_build.path == var.application_role_path,
    ])
    error_message = "All application roles must use the foundation IAM path."
  }

  assert {
    condition = alltrue([
      aws_iam_role.application_task.permissions_boundary == var.application_role_boundary_arn,
      aws_iam_role.application_task_execution.permissions_boundary == var.application_role_boundary_arn,
      aws_iam_role.application_build.permissions_boundary == var.application_role_boundary_arn,
    ])
    error_message = "All application roles must use the foundation permission boundary."
  }
}

run "new_target_names_and_partition_derived_arns_are_supported" {
  command = plan

  variables {
    deployment_target = "core"
  }

  assert {
    condition = (
      aws_iam_role_policy_attachment.application_task_execution.policy_arn ==
      "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
    )
    error_message = "Application IAM policy ARNs must use the active AWS partition."
  }
}

run "application_role_names_are_owned_by_data_chord" {
  command = plan

  assert {
    condition = alltrue([
      aws_iam_role.application_task.name == "data-chord-qa-application-task",
      aws_iam_role.application_task_execution.name == "data-chord-qa-application-task-exec",
      aws_iam_role.application_build.name == "data-chord-qa-application-build",
    ])
    error_message = "Data Chord must define the final application role names."
  }
}

run "managed_https_entrypoint_uses_the_hosted_zone" {
  command = plan

  assert {
    condition = (
      aws_acm_certificate.app.domain_name == "data-chord-qa.example.com" &&
      aws_acm_certificate_validation.app.certificate_arn == aws_acm_certificate.app.arn &&
      output.app_url == "https://data-chord-qa.example.com"
    )
    error_message = "The app must create and validate its HTTPS hostname in the configured hosted zone."
  }
}

run "public_entrypoint_requires_cognito_authentication" {
  command = plan

  assert {
    condition = (
      alltrue([
        for rule in aws_security_group.alb.ingress :
        rule.from_port == 443 && rule.to_port == 443
      ]) &&
      [for action in aws_lb_listener.https.default_action : action.type] == ["authenticate-cognito", "forward"]
    )
    error_message = "The public entrypoint must accept only HTTPS and authenticate with Cognito before forwarding."
  }
}

run "programmatic_api_uses_a_private_key_and_bypasses_browser_login" {
  command = plan

  assert {
    condition = (
      data.aws_secretsmanager_secret.programmatic_api_key.name == "data-chord/qa/programmatic-api-key" &&
      toset(jsondecode(aws_iam_role_policy.application_task_execution_programmatic_api_key.policy).Statement[0].Action) == toset([
        "secretsmanager:GetSecretValue",
      ]) &&
      jsondecode(aws_iam_role_policy.application_task_execution_programmatic_api_key.policy).Statement[0].Resource == data.aws_secretsmanager_secret.programmatic_api_key.arn &&
      {
        for secret in jsondecode(aws_ecs_task_definition.application.container_definitions)[0].secrets :
        secret.name => secret.valueFrom
      }["DATA_CHORD_API_KEY"] == data.aws_secretsmanager_secret.programmatic_api_key.arn
    )
    error_message = "The application task must read its programmatic API key from the exact configured secret."
  }

  assert {
    condition = (
      aws_lb_listener_rule.programmatic_api.priority == 10 &&
      length(aws_lb_listener_rule.programmatic_api.action) == 1 &&
      aws_lb_listener_rule.programmatic_api.action[0].type == "forward" &&
      aws_lb_listener_rule.programmatic_api.action[0].target_group_arn == aws_lb_target_group.app.arn &&
      length(aws_lb_listener_rule.programmatic_api.condition) == 1 &&
      toset(one(aws_lb_listener_rule.programmatic_api.condition).path_pattern[0].values) == toset(["/api/v1/*"])
    )
    error_message = "Only the versioned programmatic API path may bypass Cognito and rely on API-key authentication."
  }
}

run "programmatic_registry_uses_only_its_configured_secret" {
  # Given an environment enables organization API keys alongside its existing key.
  variables {
    programmatic_api_key_registry_secret_name = "data-chord/qa/programmatic-api-key-registry"
  }

  override_data {
    target = data.aws_secretsmanager_secret.programmatic_api_key_registry
    values = {
      arn = "arn:aws:secretsmanager:us-east-2:084828580051:secret:data-chord/qa/programmatic-api-key-registry"
    }
  }

  # When the deployment plans the task definition and its execution role.
  command = plan

  # Then only the registry secret is added and the existing API key stays configured.
  assert {
    condition = (
      data.aws_secretsmanager_secret.programmatic_api_key_registry[0].name == var.programmatic_api_key_registry_secret_name &&
      jsondecode(aws_iam_role_policy.application_task_execution_programmatic_api_key_registry[0].policy).Statement == [{
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = data.aws_secretsmanager_secret.programmatic_api_key_registry[0].arn
      }] &&
      { for secret in jsondecode(aws_ecs_task_definition.application.container_definitions)[0].secrets : secret.name => secret.valueFrom } == {
        DATA_CHORD_API_KEY          = data.aws_secretsmanager_secret.programmatic_api_key.arn
        DATA_CHORD_API_KEY_REGISTRY = data.aws_secretsmanager_secret.programmatic_api_key_registry[0].arn
      }
    )
    error_message = "The organization key registry must add access only to the configured secret."
  }
}

run "reference_data_has_a_dedicated_durable_table" {
  command = plan

  assert {
    condition = (
      toset(jsondecode(aws_iam_role_policy.application_task_reference_data.policy).Statement[0].Action) == toset([
        "dynamodb:DescribeTable",
        "dynamodb:Query",
      ]) &&
      output.reference_data_table == "data-chord-qa-reference-data" &&
      output.reference_data_table == module.data_plane.reference_data_table_name
    )
    error_message = "Reference data must use the dedicated table, read-only runtime access, and no permanent importer."
  }
}

run "harmonization_cache_is_application_owned_and_minimal" {
  command = plan

  # Given Data Chord owns reusable harmonization results,
  # when the application infrastructure is planned,
  # then it creates one protected point-lookup table with only runtime read/write access.
  assert {
    condition = (
      toset(jsondecode(aws_iam_role_policy.application_task_harmonization_cache.policy).Statement[0].Action) == toset([
        "dynamodb:DescribeTable",
        "dynamodb:GetItem",
        "dynamodb:PutItem",
      ]) &&
      output.harmonization_cache_table == "data-chord-qa-harmonization-cache" &&
      output.harmonization_cache_table == module.data_plane.harmonization_cache_table_name
    )
    error_message = "The harmonization cache must be one protected point-lookup table with minimal runtime access."
  }

  # Given the task receives its infrastructure settings from OpenTofu,
  # when its environment is decoded,
  # then it points at the application-owned cache and uses no separate cache contract.
  assert {
    condition = {
      for item in jsondecode(aws_ecs_task_definition.application.container_definitions)[0].environment :
      item.name => item.value
    }["DATA_CHORD_HARMONIZATION_CACHE_TABLE"] == output.harmonization_cache_table
    error_message = "The application task must receive the managed harmonization cache table name."
  }
}

run "cde_recommendation_cache_is_application_owned_and_disposable" {
  command = plan

  # Given CDE rankings are derived data,
  # when the application infrastructure is planned,
  # then it creates one expiring cache with only batch read/write access.
  assert {
    condition = (
      toset(jsondecode(aws_iam_role_policy.application_task_cde_recommendation_cache.policy).Statement[0].Action) == toset([
        "dynamodb:BatchGetItem",
        "dynamodb:BatchWriteItem",
        "dynamodb:DescribeTable",
      ]) &&
      output.cde_recommendation_cache_table == "data-chord-qa-cde-recommendation-cache" &&
      output.cde_recommendation_cache_table == module.data_plane.cde_recommendation_cache_table_name
    )
    error_message = "The CDE recommendation cache must be an expiring application-owned batch cache."
  }

  # Given the ECS task owns recommendation execution,
  # when its environment is decoded,
  # then it receives the managed cache table name.
  assert {
    condition = {
      for item in jsondecode(aws_ecs_task_definition.application.container_definitions)[0].environment :
      item.name => item.value
    }["DATA_CHORD_CDE_RECOMMENDATION_CACHE_TABLE"] == output.cde_recommendation_cache_table
    error_message = "The application task must receive the CDE recommendation cache table name."
  }
}

run "ecs_service_output_uses_the_managed_service_identity" {
  command = plan

  assert {
    condition     = output.ecs_service_name == aws_ecs_service.app.name
    error_message = "The ECS service output must use the managed service identity."
  }
}

run "codebuild_prepares_trust_before_source_and_uses_only_its_app_credential" {
  command = plan

  # Given source must not be downloaded before the worker trust audit,
  # When the CodeBuild project is planned,
  # Then AWS performs no managed source fetch and its inline recipe starts the bootstrap.
  assert {
    condition = (
      aws_codebuild_project.app_image.source[0].type == "NO_SOURCE" &&
      aws_codebuild_project.app_image.source[0].location == null &&
      length(aws_codebuild_project.app_image.source[0].auth) == 0 &&
      yamldecode(aws_codebuild_project.app_image.source[0].buildspec).phases.install.commands[0] == local.source_bootstrap
    )
    error_message = "CodeBuild must bootstrap worker trust before fetching application source."
  }

  # Given the source bootstrap uses the configured read-only GitHub App,
  # When the build-role policy is planned,
  # Then it has no CodeConnections token or connection access.
  assert {
    condition = !anytrue([
      for statement in jsondecode(aws_iam_role_policy.application_build.policy).Statement :
      anytrue([for action in flatten([statement.Action]) : startswith(action, "codeconnections:")])
    ])
    error_message = "The build role must not retain unused managed source credentials."
  }

  # Given the image build reads one GitHub App secret after the trust audit,
  # When the build-role policy is planned,
  # Then secret access stays limited to that configured credential.
  assert {
    condition = (
      data.aws_secretsmanager_secret.github_app.name == "data-chord/build/github-app" &&
      anytrue([
        for statement in jsondecode(aws_iam_role_policy.application_build.policy).Statement :
        statement.Resource == data.aws_secretsmanager_secret.github_app.arn
      ])
    )
    error_message = "CodeBuild must read only the configured GitHub App credential."
  }
}

run "agentic_harmonization_is_the_only_scaled_runtime" {
  command = plan

  assert {
    condition = (
      aws_ecs_task_definition.application.cpu == tostring(4096) &&
      aws_ecs_task_definition.application.memory == tostring(8192) &&
      var.agentic_workers == 100
    )
    error_message = "Agentic harmonization must default to the larger task shape and 100 workers."
  }

  # Given agentic harmonization uses AWS short-term bearer tokens and the default project,
  # when the ECS task policy is planned,
  # then it permits only token use and inference on that project.
  assert {
    condition = alltrue([
      anytrue([
        for statement in jsondecode(aws_iam_role_policy.application_task_bedrock_mantle.policy).Statement :
        toset(statement.Action) == toset([
          "bedrock:CallWithBearerToken",
          "bedrock-mantle:CallWithBearerToken",
        ]) && statement.Resource == "*"
      ]),
      anytrue([
        for statement in jsondecode(aws_iam_role_policy.application_task_bedrock_mantle.policy).Statement :
        toset(statement.Action) == toset(["bedrock-mantle:CreateInference"]) &&
        statement.Resource == "arn:aws:bedrock-mantle:us-east-2:084828580051:project/default"
      ]),
    ])
    error_message = "The task role must allow bearer-token use and inference only on the account's default Bedrock project."
  }
}

run "application_owns_a_minimal_public_network" {
  command = plan

  assert {
    condition = (
      aws_vpc.app[0].cidr_block == "10.0.0.0/16" &&
      aws_vpc.app[0].enable_dns_support &&
      aws_vpc.app[0].enable_dns_hostnames &&
      length(aws_subnet.public) == 2 &&
      alltrue([
        for subnet in aws_subnet.public :
        subnet.vpc_id == aws_vpc.app[0].id && subnet.map_public_ip_on_launch
      ]) &&
      length(distinct([for subnet in aws_subnet.public : subnet.availability_zone])) == 2
    )
    error_message = "The application must own two public subnets in separate availability zones."
  }

  assert {
    condition = (
      aws_internet_gateway.app[0].vpc_id == aws_vpc.app[0].id &&
      data.aws_route_table.main[0].vpc_id == aws_vpc.app[0].id &&
      aws_route.public_internet[0].destination_cidr_block == "0.0.0.0/0" &&
      aws_route.public_internet[0].gateway_id == aws_internet_gateway.app[0].id
    )
    error_message = "The VPC main route table must use the application internet gateway."
  }
}

run "workflow_storage_uses_the_canonical_deployment_prefix" {
  command = plan

  assert {
    condition = (
      local.deployment_prefix == "datachord/bdf/qa" &&
      anytrue([
        for environment_variable in jsondecode(aws_ecs_task_definition.application.container_definitions)[0].environment :
        environment_variable.name == "DATA_CHORD_S3_PREFIX" && environment_variable.value == local.deployment_prefix
      ]) &&
      anytrue([
        for statement in jsondecode(aws_iam_role_policy.application_task_workflow_storage.policy).Statement :
        try(statement.Resource, "") == "${module.data_plane.workflow_bucket_arn}/${local.deployment_prefix}/*"
      ])
    )
    error_message = "Workflow storage must use datachord/<target>/<stage>."
  }
}

run "runtime_and_entrypoint_use_the_application_network" {
  command = plan

  assert {
    condition = (
      aws_security_group.alb.vpc_id == aws_vpc.app[0].id &&
      aws_security_group.task.vpc_id == aws_vpc.app[0].id &&
      aws_lb_target_group.app.vpc_id == aws_vpc.app[0].id &&
      toset(aws_lb.app.subnets) == toset(local.public_subnet_ids) &&
      toset(aws_ecs_service.app.network_configuration[0].subnets) == toset(local.public_subnet_ids) &&
      aws_ecs_service.app.network_configuration[0].assign_public_ip
    )
    error_message = "The ALB and Fargate task must use the application-owned public network."
  }
}


run "fresh_network_uses_only_standard_log_groups" {
  # Given a deployment creates its own network without a legacy access-log bucket.
  # When its application infrastructure is planned.
  command = plan

  # Then it keeps 14-day app/build logs and creates no access-log bucket.
  assert {
    condition = (
      length(aws_s3_bucket.alb_logs) == 0 &&
      length(aws_lb.app.access_logs) == 0 &&
      aws_cloudwatch_log_group.app.retention_in_days == 14 &&
      aws_cloudwatch_log_group.codebuild.retention_in_days == 14
    )
    error_message = "Fresh deployments must retain standard logs without adding a legacy log bucket."
  }
}

run "existing_production_network_is_retained" {
  # Given production keeps its shared network and existing access-log bucket.
  variables {
    environment = "prod"
    existing_network = {
      vpc_id                                              = "vpc-0123456789abcdef0"
      public_subnet_ids                                   = ["subnet-0123456789abcdef0", "subnet-0123456789abcdef1"]
      load_balancer_name                                  = "data-chord-prod-alb"
      load_balancer_logs_bucket                           = "data-chord-prod-alb-logs-084828580051-us-east-2"
      secretsmanager_endpoint_id                          = "vpce-0123456789abcdef0"
      additional_secretsmanager_client_security_group_ids = []
    }
  }

  # When the normal full infrastructure root is planned.
  command = plan

  # Then it retains the network and keeps Secrets Manager reachable.
  assert {
    condition = (
      length(aws_vpc.app) == 0 && length(aws_subnet.public) == 0 &&
      length(aws_internet_gateway.app) == 0 && length(aws_route.public_internet) == 0 &&
      local.vpc_id == "vpc-0123456789abcdef0" &&
      aws_lb.app.name == "data-chord-prod-alb" &&
      one(aws_lb.app.access_logs).prefix == "alb/prod" &&
      toset(aws_lb.app.subnets) == toset(var.existing_network.public_subnet_ids) &&
      aws_security_group.task.vpc_id == local.vpc_id &&
      aws_vpc_endpoint_security_group_association.secretsmanager_tasks[0].vpc_endpoint_id == var.existing_network.secretsmanager_endpoint_id
    )
    error_message = "Adopting production must preserve the shared network and endpoint access."
  }

  # Then the application owns the existing private log bucket and its 30-day retention.
  assert {
    condition = (
      length(aws_s3_bucket.alb_logs) == 1 &&
      aws_s3_bucket.alb_logs[0].bucket == var.existing_network.load_balancer_logs_bucket &&
      one(aws_lb.app.access_logs).bucket == aws_s3_bucket.alb_logs[0].bucket &&
      aws_s3_bucket_public_access_block.alb_logs[0].block_public_acls &&
      aws_s3_bucket_public_access_block.alb_logs[0].block_public_policy &&
      aws_s3_bucket_public_access_block.alb_logs[0].ignore_public_acls &&
      aws_s3_bucket_public_access_block.alb_logs[0].restrict_public_buckets &&
      one(aws_s3_bucket_lifecycle_configuration.alb_logs[0].rule).expiration[0].days == 30
    )
    error_message = "Production access logs must remain private, managed, and bounded to 30 days."
  }

  # Then only the ALB delivery service can write the existing account-specific log path.
  assert {
    condition = jsondecode(aws_s3_bucket_policy.alb_logs[0].policy) == {
      Version = "2012-10-17"
      Statement = [{
        Sid       = "AllowLoadBalancerLogDeliveryWrite"
        Effect    = "Allow"
        Principal = { Service = "logdelivery.elasticloadbalancing.amazonaws.com" }
        Action    = "s3:PutObject"
        Resource  = "${aws_s3_bucket.alb_logs[0].arn}/alb/prod/AWSLogs/084828580051/*"
      }]
    }
    error_message = "Adoption must preserve the exact ALB delivery permission and log prefix."
  }
}

run "workflow_writes_do_not_retain_object_history" {
  # Given workflow objects need only their current value.
  # When the full deployment is planned.
  command = plan

  # Then workflow versioning is explicitly suspended without touching state storage.
  assert {
    condition     = aws_s3_bucket_versioning.managed_workflow.versioning_configuration[0].status == "Suspended"
    error_message = "Workflow storage must stop retaining future object versions."
  }
}

run "prepare_flat_catalog_keeps_the_legacy_table_selected" {
  # Given a deployment prepares a flat catalog beside the legacy catalog.
  variables {
    reference_catalog = "prepare_flat"
  }

  # When OpenTofu plans the deployment.
  command = plan

  # Then the legacy source stays selected and the new destination is protected.
  assert {
    condition = (
      output.reference_data_table == module.data_plane.reference_data_table_name &&
      aws_dynamodb_table.flat_reference_catalog[0].name == "data-chord-qa-reference-data-flat" &&
      aws_dynamodb_table.flat_reference_catalog[0].deletion_protection_enabled &&
      aws_dynamodb_table.flat_reference_catalog[0].point_in_time_recovery[0].enabled
    )
    error_message = "Preparing a flat catalog must keep the current table connected and create a protected destination."
  }
}

run "flat_catalog_switch_keeps_both_tables" {
  # Given the flat table is ready to serve requests.
  variables {
    reference_catalog = "flat"
  }

  # When the mock deploy applies the flat selection.
  command = apply

  # Then the task uses the flat table with scoped read access, and the legacy table is retained.
  assert {
    condition = (
      output.reference_data_table == aws_dynamodb_table.flat_reference_catalog[0].name &&
      module.data_plane.reference_data_table_name == "data-chord-qa-reference-data" &&
      one([
        for item in jsondecode(aws_ecs_task_definition.application.container_definitions)[0].environment :
        item.value if item.name == "DATA_CHORD_REFERENCE_TABLE"
      ]) == output.reference_data_table &&
      jsondecode(aws_iam_role_policy.application_task_flat_reference_catalog[0].policy).Statement[0].Resource
      == aws_dynamodb_table.flat_reference_catalog[0].arn &&
      toset(jsondecode(aws_iam_role_policy.application_task_flat_reference_catalog[0].policy).Statement[0].Action)
      == toset(["dynamodb:DescribeTable", "dynamodb:Query"])
    )
    error_message = "The task must select the flat catalog, have scoped read access, and retain the legacy table for rollback."
  }
}
